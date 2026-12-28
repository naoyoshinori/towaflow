"""AcpRpcTransport: matching replies to callers and releasing callers that would otherwise hang."""

from __future__ import annotations

import queue
import threading
import time
import unittest

import pytest

from tests.support.waiters.polling import wait_until
from towaflow.agents.acp.client import AcpProtocolError
from towaflow.agents.acp.transport import AcpRpcTransport

pytestmark = pytest.mark.domain_agent_acl


class FakeClient:
    """Just what the transport uses of an AcpClient."""

    pid = 1
    stderr_tail = ""

    def __init__(self):
        self.incoming: queue.Queue = queue.Queue()
        self.written: list[dict] = []
        self.sent: list[tuple] = []
        self.running = True
        self._ids = iter(range(1, 1000))

    def next_id(self):
        return next(self._ids)

    def write(self, message):
        self.written.append(message)

    def alive(self):
        return self.running

    def poll_message(self, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except queue.Empty:
            return None

    def send_notification(self, method, params):
        self.sent.append(("notification", method, params))

    def send_result(self, rpc_id, result):
        self.sent.append(("result", rpc_id, result))


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.messages: list = []
        self.eofs: list = []
        self.transport = AcpRpcTransport(
            self.client,
            on_message=lambda kind, msg: self.messages.append((kind, msg)),
            on_eof=self.eofs.append,
        )
        self.transport.open()
        self.transport.start_dispatch()
        self.addCleanup(self.transport.close)

    def call_in_thread(self, method="session/new", timeout=30.0):
        outcome: dict = {}

        def run():
            started = time.monotonic()
            try:
                outcome["result"] = self.transport.call_rpc(method, {}, timeout=timeout)
            except Exception as exc:  # the test looks at what was raised
                outcome["error"] = exc
            outcome["finished"] = time.monotonic()
            outcome["seconds"] = outcome["finished"] - started

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        wait_until(lambda: self.client.written, "ACP request to be written", timeout=2.0, every=0.01)
        return thread, outcome

    def test_a_reply_goes_to_the_caller_waiting_for_it_and_nothing_else_does(self):
        thread, outcome = self.call_in_thread()
        request_id = self.client.written[0]["id"]

        self.client.incoming.put(("msg", {"method": "session/update", "params": {}}))
        self.client.incoming.put(("msg", {"id": request_id, "result": {"sessionId": "s1"}}))
        thread.join(timeout=2)

        self.assertEqual(outcome["result"], {"sessionId": "s1"})
        self.assertEqual(self.messages, [("msg", {"method": "session/update", "params": {}})])

    def test_a_reply_nobody_waits_for_is_passed_on(self):
        self.client.incoming.put(("msg", {"id": 999, "result": {}}))

        wait_until(lambda: self.messages, "unmatched ACP reply to be passed on", timeout=2.0, every=0.01)

        self.assertEqual(self.messages, [("msg", {"id": 999, "result": {}})])

    def test_an_error_reply_raises_with_its_code(self):
        thread, outcome = self.call_in_thread()
        self.client.incoming.put(
            ("msg", {"id": self.client.written[0]["id"], "error": {"code": -32000, "message": "no"}})
        )
        thread.join(timeout=2)

        self.assertIsInstance(outcome["error"], AcpProtocolError)
        self.assertEqual(str(outcome["error"]), "no")

    def test_a_request_that_gets_no_reply_times_out_and_leaves_no_waiter(self):
        thread, outcome = self.call_in_thread(timeout=0.3)
        thread.join(timeout=3)

        self.assertIn("timed out waiting for ACP 'session/new'", str(outcome["error"]))
        self.assertLess(outcome["seconds"], 2)
        self.assertEqual(self.transport._waiters, {})

    def test_closing_releases_a_waiting_caller_at_once(self):
        thread, outcome = self.call_in_thread(timeout=30)
        wait_until(lambda: bool(self.transport._waiters), "caller to register waiter", timeout=2.0, every=0.01)

        closed_at = time.monotonic()
        self.transport.close()
        thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertIsInstance(outcome["error"], AcpProtocolError)
        # at once: not the 30 s of the timeout, and not the next 0.2 s poll of the waiting caller either
        self.assertLess(outcome["finished"] - closed_at, 0.15)
        self.assertEqual(self.transport._waiters, {})

    def test_closing_releases_every_waiting_caller(self):
        outcomes = []
        threads = []
        for _ in range(3):
            written = len(self.client.written)
            outcome: dict = {}

            def run(outcome=outcome):
                try:
                    self.transport.call_rpc("m", {}, timeout=30)
                except Exception as exc:
                    outcome["error"] = exc

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            wait_until(
                lambda prev=written: len(self.client.written) > prev,
                "ACP caller thread to write request",
                timeout=2.0,
                every=0.01,
            )
            threads.append(thread)
            outcomes.append(outcome)

        self.transport.close()
        for thread in threads:
            thread.join(timeout=3)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertTrue(all(isinstance(outcome.get("error"), AcpProtocolError) for outcome in outcomes))

    def test_a_request_after_closing_is_refused_without_writing(self):
        self.transport.close()

        with self.assertRaisesRegex(AcpProtocolError, "not running"):
            self.transport.call_rpc("session/new", {}, timeout=1)

        self.assertEqual(self.client.written, [])

    def test_the_end_of_the_output_releases_waiters_and_is_reported_once(self):
        thread, outcome = self.call_in_thread(timeout=30)

        self.client.running = False
        self.client.incoming.put(("eof", None))
        thread.join(timeout=3)

        self.assertIsInstance(outcome["error"], AcpProtocolError)
        self.assertIn("closed stdout", str(outcome["error"]))
        self.assertLess(outcome["seconds"], 2)
        wait_until(lambda: self.eofs, "ACP EOF callback to be invoked", timeout=2.0, every=0.01)
        self.assertEqual(self.eofs, [False])  # the Agent ended it, nobody stopped the transport

    def test_the_end_of_the_output_after_closing_says_it_was_asked_for(self):
        self.transport.close()
        self.client.incoming.put(("eof", None))

        wait_until(lambda: self.eofs, "ACP EOF callback after close", timeout=2.0, every=0.01)

        self.assertEqual(self.eofs, [True])

    def test_cancelling_tells_the_agent_and_answers_what_it_still_waits_on(self):
        self.transport.send_cancel("ses_1", [("p1", "permission"), ("q1", "question")])

        self.assertEqual(
            self.client.sent,
            [
                ("notification", "session/cancel", {"sessionId": "ses_1"}),
                ("result", "p1", {"outcome": {"outcome": "cancelled"}}),
                ("result", "q1", {"action": "cancel"}),
            ],
        )


if __name__ == "__main__":
    unittest.main()
