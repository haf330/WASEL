"""Per-key reentrant locks with ref-counted cleanup and strict lock-order checks."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

LEVEL_POLL = 1
LEVEL_CASE = 2
LEVEL_PERSON = 3

_thread_state = threading.local()


def _held_stack() -> list[tuple[int, str]]:
    stack = getattr(_thread_state, "held_locks", None)
    if stack is None:
        stack = []
        _thread_state.held_locks = stack
    return stack


class _LockEntry:
    __slots__ = ("lock", "waiters")

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.waiters = 0


class KeyedLocks:
    """Thread-safe keyed `RLock` registry that releases unused entries without races.

    When `level` is set, enforces a strict global partial order (`LEVEL_POLL < LEVEL_CASE <
    LEVEL_PERSON`) and forbids holding two different keys at the same level on one thread.
    """

    def __init__(self, *, level: int | None = None, name: str = "") -> None:
        self.level = level
        self.name = name or (f"level-{level}" if level is not None else "unranked")
        self._guard = threading.Lock()
        self._entries: dict[str, _LockEntry] = {}

    def _check_order(self, key: str) -> None:
        if self.level is None:
            return
        for held_level, held_key in _held_stack():
            if held_level > self.level or (held_level == self.level and held_key != key):
                raise RuntimeError(
                    f"lock order violation: holding ({held_level}, {held_key!r}), "
                    f"attempting {self.name} ({self.level}, {key!r})"
                )

    def _acquire(self, key: str, *, blocking: bool) -> _LockEntry | None:
        self._check_order(key)
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                entry = _LockEntry()
                self._entries[key] = entry
            entry.waiters += 1
        acquired = entry.lock.acquire(blocking=blocking)
        if not acquired:
            with self._guard:
                entry.waiters -= 1
                if entry.waiters == 0 and self._entries.get(key) is entry:
                    self._entries.pop(key, None)
            return None
        if self.level is not None:
            _held_stack().append((self.level, key))
        return entry

    def _release(self, key: str, entry: _LockEntry) -> None:
        if self.level is not None:
            stack = _held_stack()
            for index in range(len(stack) - 1, -1, -1):
                if stack[index] == (self.level, key):
                    stack.pop(index)
                    break
        try:
            entry.lock.release()
        finally:
            with self._guard:
                entry.waiters -= 1
                if entry.waiters == 0 and self._entries.get(key) is entry:
                    self._entries.pop(key, None)

    @contextmanager
    def hold(self, key: str) -> Iterator[None]:
        entry = self._acquire(key, blocking=True)
        assert entry is not None
        try:
            yield
        finally:
            self._release(key, entry)

    @contextmanager
    def try_hold(self, key: str) -> Iterator[bool]:
        entry = self._acquire(key, blocking=False)
        if entry is None:
            yield False
            return
        try:
            yield True
        finally:
            self._release(key, entry)

    def active_count(self) -> int:
        with self._guard:
            return len(self._entries)
