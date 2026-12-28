import logging
import time
import unittest

import pytest

from towaflow.orchestration.lifecycle import stop_execution

pytestmark = pytest.mark.domain_platform


class _System:
    def __init__(self, name, calls, *, running=(), delay=0.0, fail=False):
        self.name, self.calls, self.running, self.delay, self.fail = name, calls, list(running), delay, fail
        self.deadline = None

    def request_shutdown(self):
        self.calls.append(f"request {self.name}")
        if self.fail:
            raise RuntimeError("boom")

    def wait_for_shutdown(self, deadline):
        self.calls.append(f"wait {self.name}")
        self.deadline = deadline
        time.sleep(self.delay)
        return self.running


class StopExecutionTests(unittest.TestCase):
    def test_every_system_is_signalled_before_any_is_waited_for_and_the_database_closes_last(self):
        calls = []
        a, b = _System("a", calls), _System("b", calls)
        left = stop_execution([a, b], lambda: calls.append("close"), budget_sec=5)
        self.assertEqual(left, [])
        self.assertEqual(calls, ["request a", "request b", "wait a", "wait b", "close"])

    def test_the_systems_share_one_deadline(self):
        calls = []
        a, b = _System("a", calls, delay=0.1), _System("b", calls)
        before = time.monotonic()
        stop_execution([a, b], lambda: None, budget_sec=7)
        self.assertEqual(a.deadline, b.deadline)  # the second never gets a fresh budget
        self.assertAlmostEqual(a.deadline - before, 7, delta=1)

    def test_work_left_at_the_deadline_is_logged_and_the_database_is_still_closed(self):
        calls = []
        a = _System("a", calls, running=["alpha/CHAT#1"])
        b = _System("b", calls, running=["alpha/QUEUE#2"])
        with self.assertLogs("towaflow.daemon", level=logging.WARNING) as logged:
            left = stop_execution([a, b], lambda: calls.append("close"), budget_sec=0.1)
        self.assertEqual(left, ["alpha/CHAT#1", "alpha/QUEUE#2"])
        self.assertIn("alpha/CHAT#1, alpha/QUEUE#2", logged.output[0])
        self.assertEqual(calls[-1], "close")

    def test_a_system_that_fails_to_stop_does_not_keep_the_others_or_the_database_open(self):
        calls = []
        a, b = _System("a", calls, fail=True), _System("b", calls)
        with self.assertLogs("towaflow.daemon", level=logging.ERROR):
            stop_execution([a, b], lambda: calls.append("close"), budget_sec=1)
        self.assertIn("wait b", calls)
        self.assertEqual(calls[-1], "close")
