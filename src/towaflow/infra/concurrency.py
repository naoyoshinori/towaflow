"""Small stdlib concurrency primitives shared across runtime components."""

from __future__ import annotations

import threading
from collections.abc import Hashable, Iterator
from contextlib import contextmanager


class KeyedLock:
    """Per-key mutual exclusion lock that automatically reclaims idle entries.

    Unlike a plain ``dict[key, threading.Lock]``, entries are reference-counted under an internal guard lock and
    deleted as soon as no thread holds or waits on that key, preventing unbounded memory growth in long-running
    daemons while remaining completely race-free.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._entries: dict[Hashable, list] = {}  # key -> [Lock, active_count]

    @contextmanager
    def acquire(self, key: Hashable) -> Iterator[None]:
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._entries[key] = entry
            entry[1] += 1
            lock: threading.Lock = entry[0]
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._guard:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._entries[key]

    def __len__(self) -> int:
        with self._guard:
            return len(self._entries)


class RunLimiter:
    """Thread-safe shared concurrency gate for active Chat turns and Queue workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: set[Hashable] = set()

    def check(self, key: Hashable, *, limit: int) -> bool:
        """Return True if ``key`` is already active or another run fits within ``limit``."""
        with self._lock:
            return key in self._active or len(self._active) < limit

    def try_acquire(self, key: Hashable, *, limit: int) -> bool:
        """Reserve a slot for ``key`` if already active or under ``limit``; return True on success."""
        with self._lock:
            if key in self._active:
                return True
            if len(self._active) >= limit:
                return False
            self._active.add(key)
            return True

    def release(self, key: Hashable) -> None:
        with self._lock:
            self._active.discard(key)

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)
