"""Run slots: how many runs execute at once, and letting a waiting run give its slot up.

A run that waits for a person's answer would otherwise hold one of the few worker
slots for minutes or hours and starve every other run. The worker pool is larger
than the slot count; a run takes a slot to start, hands it back while it waits,
and takes one again when the answer arrives.

All of it is kept under one lock, per run: a run holds at most one slot however
many of its branches wait or resume at once, and leaving always gives it back.
A run whose answer arrived goes ahead of runs that have not started yet, and runs
start in the order they were queued.
"""

import contextvars
import threading
import time
from collections import deque

from backend.settings import env_int, run_workers

# The top-level run that the current work belongs to. Sub-flows and collaborators keep their parent's.
root_run: contextvars.ContextVar[str] = contextvars.ContextVar("root_run", default="")

_capacity = run_workers()
_cond = threading.Condition()
_runs: dict[str, dict] = {}  # run id -> {"held": bool, "waits": int, "wait_started": float | None, "waited": float}
_queue: deque = deque()  # runs waiting to start, oldest first
_resuming = 0
_in_use = 0


def pool_size() -> int:
    """Threads for runs. A run waiting for a person keeps its thread while it gives its slot up, so there must be many more threads than
    slots, or a few dozen unanswered approvals would leave free slots that no run can reach. Idle threads cost little."""
    return max(run_workers() + 8, env_int("RUN_THREADS", max(64, run_workers() * 8), 8, 4096))


def _take(state: dict) -> None:
    global _in_use
    state["held"] = True
    _in_use += 1


def _give(state: dict) -> None:
    global _in_use
    state["held"] = False
    _in_use -= 1
    _cond.notify_all()


def enter(run_id: str) -> None:
    ticket = object()
    with _cond:
        _queue.append(ticket)
        try:
            while _in_use >= _capacity or _resuming or _queue[0] is not ticket:
                _cond.wait()
            state = _runs.get(run_id)
            if state is None:
                state = _runs[run_id] = {"held": False, "waits": 0, "wait_started": None, "waited": 0.0}
            if not state["held"]:
                _take(state)
        finally:
            _queue.remove(ticket)
            _cond.notify_all()


def leave(run_id: str) -> None:
    with _cond:
        state = _runs.pop(run_id, None)
        if state and state["held"]:
            _give(state)
        _cond.notify_all()


def pause(run_id: str) -> None:
    with _cond:
        state = _runs.get(run_id)
        if state is None:
            return
        state["waits"] += 1
        if state["waits"] == 1:
            state["wait_started"] = time.monotonic()
            if state["held"]:
                _give(state)


def resume(run_id: str) -> None:
    """Take a slot again when the last of the run's waits is over. Gives up if the run ends or starts waiting again meanwhile."""
    global _resuming
    with _cond:
        state = _runs.get(run_id)
        if state is None:
            return
        state["waits"] = max(0, state["waits"] - 1)
        if state["waits"]:
            return
        if state["wait_started"] is not None:
            state["waited"] += time.monotonic() - state["wait_started"]
            state["wait_started"] = None
        _resuming += 1
        try:
            while True:
                if _runs.get(run_id) is not state or state["waits"] or state["held"]:
                    return
                if _in_use < _capacity:
                    _take(state)
                    return
                _cond.wait()
        finally:
            _resuming -= 1
            _cond.notify_all()


def waited_seconds(run_id: str) -> float:
    """How long the run has spent waiting for a person, so a run's time limit counts only the time it was working."""
    with _cond:
        state = _runs.get(run_id)
        if state is None:
            return 0.0
        started = state["wait_started"]
        return state["waited"] + (time.monotonic() - started if started is not None else 0.0)


def holders() -> list[str]:
    with _cond:
        return [run_id for run_id, state in _runs.items() if state["held"]]


def stats() -> dict:
    """Slots in use now: runs working, runs that gave their slot up while a person answers, and runs waiting for a slot."""
    with _cond:
        return {"slots": _capacity, "working": _in_use, "waiting_for_person": sum(1 for state in _runs.values() if state["waits"] and not state["held"]),
                "waiting_for_slot": len(_queue), "resuming": _resuming}
