"""Unit tests for stdlib concurrency primitives (src/towaflow/concurrency.py)."""

from __future__ import annotations

import threading
import time
import unittest

import pytest

from towaflow.infra.concurrency import KeyedLock

pytestmark = pytest.mark.domain_platform


class KeyedLockTests(unittest.TestCase):
    def test_serializes_same_key_and_reclaims_entry_when_idle(self):
        locks = KeyedLock()
        active = 0
        max_active = 0
        guard = threading.Lock()
        barrier = threading.Barrier(4)

        def worker():
            nonlocal active, max_active
            barrier.wait(timeout=5.0)
            with locks.acquire(("chat", 1)):
                with guard:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.02)
                with guard:
                    active -= 1

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(max_active, 1)
        self.assertEqual(len(locks), 0)

    def test_allows_distinct_keys_in_parallel(self):
        locks = KeyedLock()
        both_inside = threading.Barrier(2)
        errors: list[Exception] = []

        def worker(key: str):
            try:
                with locks.acquire(key):
                    both_inside.wait(timeout=2.0)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=("a",))
        t2 = threading.Thread(target=worker, args=("b",))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(locks), 0)

    def test_reclaims_entry_even_when_body_raises(self):
        locks = KeyedLock()
        with self.assertRaises(RuntimeError), locks.acquire("boom"):
            self.assertEqual(len(locks), 1)
            raise RuntimeError("fail")
        self.assertEqual(len(locks), 0)


if __name__ == "__main__":
    unittest.main()
