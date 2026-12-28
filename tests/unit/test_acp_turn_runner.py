"""Unit tests for AcpTurnRunner turn lifecycle, idle routing, cancellation, and error boundaries."""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from towaflow.agents.acp.client import AcpError
from towaflow.agents.acp.mapper import AcpTurnState
from towaflow.agents.acp.turn_runner import AcpTurnRunner, give_title, guard
from towaflow.agents.contract import AdapterError, TurnObserver

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation]


class _RecordingObserver(TurnObserver):
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.asked: list[Any] = []
        self.resolved: list[tuple[str, str, Any]] = []
        self.titles: list[str] = []

    def event(self, event) -> None:
        self.events.append(event)

    def request_asked(self, request) -> None:
        self.asked.append(request)

    def request_resolved(self, kind: str, external_id: str, reply) -> None:
        self.resolved.append((kind, external_id, reply))

    def title(self, title: str) -> None:
        self.titles.append(title)


class _FakeTransport:
    def __init__(self) -> None:
        self.cancels: list[tuple[str, list[tuple[Any, str]]]] = []

    def send_cancel(self, session_id: str, pending: list[tuple[Any, str]]) -> None:
        self.cancels.append((session_id, list(pending)))


class _FakeSession:
    def __init__(self, *, session_id: str | None = "ses_1") -> None:
        self.session_id = session_id
        self.cwd = Path(".")
        self._lock = threading.Lock()
        self._alive = True
        self.last_used = 0.0
        self.auth_methods: list[dict[str, Any]] = []
        self.abort_wait_sec = 0.2
        self._grant = None
        self.on_idle_title: Callable[..., Any] | None = None
        self.on_idle_tool_update: Callable[..., Any] | None = None
        self.transport = _FakeTransport()
        self.client = self
        self.stderr_tail = ""
        self.sent: list[tuple[str, Any, Any]] = []
        self.external_children = False
        self.send_result_error: Exception | None = None
        self.send_error_error: Exception | None = None
        self.send_request_error: Exception | None = None
        self.on_prompt_sent: Callable[..., Any] | None = None
        self._next_id = 1

    def alive(self) -> bool:
        return self._alive

    def has_external_children(self) -> bool:
        return self.external_children

    def reset_stderr(self) -> None:
        pass

    def send_request(self, method: str, params: dict[str, Any]) -> int:
        if self.send_request_error is not None:
            raise self.send_request_error
        rpc_id = self._next_id
        self._next_id += 1
        self.sent.append(("request", rpc_id, (method, params)))
        if self.on_prompt_sent is not None:
            self.on_prompt_sent(rpc_id)
        return rpc_id

    def send_result(self, rpc_id: Any, result: Any) -> None:
        if self.send_result_error is not None:
            raise self.send_result_error
        self.sent.append(("result", rpc_id, result))

    def send_error(self, rpc_id: Any, code: int, message: str) -> None:
        if self.send_error_error is not None:
            raise self.send_error_error
        self.sent.append(("error", rpc_id, (code, message)))


class AcpTurnRunnerBranchTests(unittest.TestCase):
    def test_guard_and_give_title_isolate_observer_exceptions(self) -> None:
        class _BrokenObserver(_RecordingObserver):
            def title(self, title: str) -> None:
                raise RuntimeError("title failed")

        obs = _BrokenObserver()
        give_title(None, obs)
        give_title("My Title", obs)
        guard(lambda: (_ for _ in ()).throw(RuntimeError("observer failed")))

    def test_idle_routing_handles_titles_tools_unknown_requests_and_ignores_noise(self) -> None:
        session = _FakeSession()
        idle_titles: list[str] = []
        idle_tools: list[dict[str, Any]] = []
        session.on_idle_title = idle_titles.append
        session.on_idle_tool_update = idle_tools.append
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]

        # Unsolicited JSON-RPC reply between turns is dropped silently.
        runner.route("msg", {"id": 99, "result": {}})
        self.assertEqual(session.sent, [])

        # Unknown request while idle receives -32601 error; AcpError on send is swallowed.
        runner.route("msg", {"id": 10, "method": "fs/read_text_file", "params": {}})
        self.assertEqual(
            session.sent[-1], ("error", 10, (-32601, "Method not supported while idle: fs/read_text_file"))
        )

        session.send_error_error = AcpError("pipe closed")
        runner.route("msg", {"id": 11, "method": "fs/write_text_file", "params": {}})
        session.send_error_error = None

        # Non-session/update, wrong sessionId, non-dict update, unknown sessionUpdate, empty toolCallId are ignored.
        for noise in (
            {"method": "other/event", "params": {}},
            {"method": "session/update", "params": {"sessionId": "other", "update": {}}},
            {"method": "session/update", "params": {"sessionId": "ses_1", "update": "bad"}},
            {"method": "session/update", "params": {"sessionId": "ses_1", "update": {"sessionUpdate": "unknown"}}},
            {
                "method": "session/update",
                "params": {"sessionId": "ses_1", "update": {"sessionUpdate": "tool_call", "toolCallId": ""}},
            },
        ):
            runner.route("msg", noise)
        self.assertEqual(runner.open_background_tools(), [])

        # Idle title updates forward to on_idle_title (deduplicated) and to lease_observer when leased.
        title_msg = {
            "method": "session/update",
            "params": {
                "sessionId": "ses_1",
                "update": {"sessionUpdate": "session_info_update", "title": "First Title"},
            },
        }
        runner.route("msg", title_msg)
        runner.route("msg", title_msg)
        self.assertEqual(idle_titles, ["First Title"])

        lease_obs = _RecordingObserver()
        with runner.lease(lease_obs):
            runner.route(
                "msg",
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "ses_1",
                        "update": {"sessionUpdate": "session_info_update", "title": "Leased Title"},
                    },
                },
            )
        self.assertEqual(lease_obs.titles, ["Leased Title"])

        # After a turn completes, _idle_tool_state tracks the session and forwards idle tool updates.
        session.on_prompt_sent = lambda rpc_id: runner.inbox.put(  # type: ignore[union-attr]
            ("msg", {"id": rpc_id, "result": {"stopReason": "end_turn"}})
        )
        self.assertEqual(runner.run_turn("init", _RecordingObserver()).status, "exited")
        session.on_prompt_sent = None
        runner.route(
            "msg",
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "bg_1",
                        "name": "bash",
                        "title": "sleep 1",
                        "status": "in_progress",
                    },
                },
            },
        )
        self.assertEqual(len(runner.open_background_tools()), 1)
        self.assertTrue(runner.has_background_activity())
        self.assertTrue(idle_tools)

        runner.route(
            "msg",
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "bg_1",
                        "name": "bash",
                        "status": "completed",
                    },
                },
            },
        )
        self.assertEqual(runner.open_background_tools(), [])
        session._alive = False
        self.assertFalse(runner.has_background_activity())

    def test_deliver_and_is_pending_validation_and_transport_errors(self) -> None:
        session = _FakeSession()
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]

        # Unknown kind.
        with self.assertRaises(AdapterError):
            runner.deliver("other", "x", "y")
        self.assertFalse(runner.is_pending("other", "x"))

        # No active turn state.
        self.assertFalse(runner.is_pending("permission", "t1:1"))
        with self.assertRaises(AdapterError):
            runner.deliver("permission", "t1:1", "once")

        # Active state with kind mismatch and transport failure.
        state = AcpTurnState("ses_1")
        state.pending["t1:1"] = (1, "permission", {"once": "opt_once"})
        runner._state = state
        runner._observer = None
        with self.assertRaises(AdapterError):
            runner.deliver("question", "t1:1", "yes")

        session.send_result_error = AcpError("broken pipe")
        with self.assertRaisesRegex(AdapterError, "could not send the reply"):
            runner.deliver("permission", "t1:1", "once")

        # Dead session raises AdapterError from is_pending.
        session._alive = False
        with self.assertRaises(AdapterError):
            runner.is_pending("permission", "t1:1")

    def test_wait_for_background_returns_cancelled_dead_done_and_timeout(self) -> None:
        session = _FakeSession()
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]

        cancel = threading.Event()
        cancel.set()
        self.assertEqual(runner.wait_for_background(cancel, timeout_sec=1.0), "cancelled")

        session._alive = False
        self.assertEqual(runner.wait_for_background(None, timeout_sec=1.0), "dead")

        session._alive = True
        self.assertEqual(runner.wait_for_background(None, timeout_sec=1.0, include_tools=True), "done")

        session.external_children = True
        self.assertEqual(
            runner.wait_for_background(None, timeout_sec=0.02, poll_interval_sec=0.01, include_tools=True),
            "timeout",
        )

    def test_run_turn_handles_missing_session_id_send_error_eof_rpc_error_and_cancel(self) -> None:
        # 1) Missing session_id raises RuntimeError.
        no_id_session = _FakeSession(session_id=None)
        no_id_runner = AcpTurnRunner(no_id_session)  # type: ignore[arg-type]
        with self.assertRaises(RuntimeError):
            no_id_runner.run_turn("hi", _RecordingObserver())

        # 2) AcpError when sending session/prompt returns failed TurnResult.
        s_send = _FakeSession()
        s_send.send_request_error = AcpError("stdin closed")
        obs_send = _RecordingObserver()
        res_send = AcpTurnRunner(s_send).run_turn("hi", obs_send)  # type: ignore[arg-type]
        self.assertEqual(res_send.status, "failed")
        self.assertIn("stdin closed", res_send.reason or "")
        self.assertEqual([e.type for e in obs_send.events][-1], "agent.failed")

        # 3) EOF before prompt reply returns failed TurnResult including stderr tail.
        s_eof = _FakeSession()
        s_eof.stderr_tail = "fatal crash"
        r_eof = AcpTurnRunner(s_eof)  # type: ignore[arg-type]
        s_eof.on_prompt_sent = lambda _id: r_eof.inbox.put(("eof", {}))  # type: ignore[union-attr]
        obs_eof = _RecordingObserver()
        res_eof = r_eof.run_turn("hi", obs_eof)
        self.assertEqual(res_eof.status, "failed")
        self.assertIn("fatal crash", res_eof.reason or "")

        # 4) EOF after cancel returns cancelled TurnResult.
        s_eof_c = _FakeSession()
        r_eof_c = AcpTurnRunner(s_eof_c)  # type: ignore[arg-type]
        cancel_eof = threading.Event()
        cancel_eof.set()
        s_eof_c.on_prompt_sent = lambda _id: r_eof_c.inbox.put(("eof", {}))  # type: ignore[union-attr]
        res_eof_c = r_eof_c.run_turn("hi", _RecordingObserver(), cancel=cancel_eof)
        self.assertEqual(res_eof_c.status, "cancelled")

        # 5) JSON-RPC error response returns failed TurnResult and drains trailing idle messages.
        s_err = _FakeSession()
        drained_titles: list[str] = []
        s_err.on_idle_title = drained_titles.append
        r_err = AcpTurnRunner(s_err)  # type: ignore[arg-type]

        def _push_err(rpc_id: int) -> None:
            assert r_err.inbox is not None
            r_err.inbox.put(("msg", {"id": rpc_id, "error": {"code": -32000, "message": "auth required"}}))
            r_err.inbox.put(
                (
                    "msg",
                    {
                        "method": "session/update",
                        "params": {
                            "sessionId": "ses_1",
                            "update": {"sessionUpdate": "session_info_update", "title": "Drained Title"},
                        },
                    },
                )
            )

        s_err.on_prompt_sent = _push_err
        obs_err = _RecordingObserver()
        res_err = r_err.run_turn("hi", obs_err)
        self.assertEqual(res_err.status, "failed")
        self.assertIn("auth required", res_err.reason or "")
        self.assertEqual(drained_titles, ["Drained Title"])

        # 6) JSON-RPC error response after cancel returns cancelled TurnResult.
        s_err_c = _FakeSession()
        r_err_c = AcpTurnRunner(s_err_c)  # type: ignore[arg-type]
        cancel_err = threading.Event()
        cancel_err.set()
        s_err_c.on_prompt_sent = lambda rpc_id: r_err_c.inbox.put(  # type: ignore[union-attr]
            ("msg", {"id": rpc_id, "error": {"code": -32000, "message": "interrupted"}})
        )
        res_err_c = r_err_c.run_turn("hi", _RecordingObserver(), cancel=cancel_err)
        self.assertEqual(res_err_c.status, "cancelled")

        # 7) Client dying while cancelled and waiting on empty inbox returns cancelled.
        s_dead_c = _FakeSession()
        r_dead_c = AcpTurnRunner(s_dead_c)  # type: ignore[arg-type]
        cancel_dead = threading.Event()
        cancel_dead.set()
        s_dead_c._alive = False
        res_dead_c = r_dead_c.run_turn("hi", _RecordingObserver(), cancel=cancel_dead)
        self.assertEqual(res_dead_c.status, "cancelled")


if __name__ == "__main__":
    unittest.main()
