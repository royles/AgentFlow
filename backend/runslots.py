"""Run slots: how many runs execute at once, and letting a waiting run give its slot up.

A run that waits for a person's answer would otherwise hold one of the few worker
slots for minutes or hours and starve every other run. The worker pool is larger
than the slot count; a run takes a slot to start, hands it back while it waits,
and takes one again when the answer arrives.
"""

import contextvars
import threading

from backend.settings import run_workers

# The top-level run that the current work belongs to. Sub-flows and collaborators keep their parent's.
root_run: contextvars.ContextVar[str] = contextvars.ContextVar("root_run", default="")

_slots = threading.Semaphore(run_workers())
_lock = threading.Lock()
_holding: set[str] = set()
_released: set[str] = set()
_waiting: dict[str, int] = {}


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
    if held:
        _slots.release()


def pause(run_id: str) -> None:
    with _lock:
        _waiting[run_id] = _waiting.get(run_id, 0) + 1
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
        take = run_id in _released
    if take:
        _slots.acquire()
        with _lock:
            _released.discard(run_id)
            _holding.add(run_id)
