"""Run slots: how many runs execute at once, and letting a waiting run give its slot up.

A run that waits for a person's answer would otherwise hold one of the few worker
slots for minutes or hours and starve every other run. The worker pool is larger
than the slot count; a run takes a slot to start, hands it back while it waits,
and takes one again when the answer arrives.
"""

import contextvars
import threading
import time

from backend.settings import run_workers

# The top-level run that the current work belongs to. Sub-flows and collaborators keep their parent's.
root_run: contextvars.ContextVar[str] = contextvars.ContextVar("root_run", default="")

_slots = threading.Semaphore(run_workers())
_lock = threading.Lock()
_holding: set[str] = set()
_released: set[str] = set()
_waiting: dict[str, int] = {}
_wait_started: dict[str, float] = {}
_wait_total: dict[str, float] = {}


def pool_size() -> int:
    return max(8, run_workers() * 4)


def enter(run_id: str) -> None:
    _slots.acquire()
    with _lock:
        _holding.add(run_id)


def leave(run_id: str) -> None:
    with _lock:
        held = run_id in _holding
        _holding.discard(run_id)
        _released.discard(run_id)
        _waiting.pop(run_id, None)
        _wait_started.pop(run_id, None)
        _wait_total.pop(run_id, None)
    if held:
        _slots.release()


def pause(run_id: str) -> None:
    with _lock:
        _waiting[run_id] = _waiting.get(run_id, 0) + 1
        if _waiting[run_id] == 1:
            _wait_started[run_id] = time.monotonic()
        give = _waiting[run_id] == 1 and run_id in _holding
        if give:
            _holding.discard(run_id)
            _released.add(run_id)
    if give:
        _slots.release()


def resume(run_id: str) -> None:
    with _lock:
        count = _waiting.get(run_id, 0) - 1
        if count > 0:
            _waiting[run_id] = count
            return
        _waiting.pop(run_id, None)
        started = _wait_started.pop(run_id, None)
        if started is not None:
            _wait_total[run_id] = _wait_total.get(run_id, 0.0) + time.monotonic() - started
        take = run_id in _released
    if take:
        _slots.acquire()
        with _lock:
            _released.discard(run_id)
            _holding.add(run_id)


def waited_seconds(run_id: str) -> float:
    """How long the run has spent waiting for a person, so a run's time limit counts only the time it was working."""
    with _lock:
        started = _wait_started.get(run_id)
        return _wait_total.get(run_id, 0.0) + (time.monotonic() - started if started is not None else 0.0)
