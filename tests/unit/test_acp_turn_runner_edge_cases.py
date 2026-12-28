"""Regression tests for Batch 5 (0116): ACP turn runner, permissions, capabilities, probe/adapter EnvPolicy, mapper."""

from __future__ import annotations

import queue
import threading
import sys
import unittest
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from towaflow.agents.acp.adapter import AcpAdapter, PreparedAcp
from towaflow.agents.acp.mapper import AcpTurnState
from towaflow.agents.acp.permissions import handle_agent_request
from towaflow.agents.acp.pool import AcpSessionPool
from towaflow.agents.acp.probe import probe_acp
from towaflow.agents.acp.session_setup import supports_close, supports_load, supports_resume
from towaflow.agents.contract import AdapterError, TurnObserver
from towaflow.execution.process_runner import EnvPolicy

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation]


class _RecordingObserver(TurnObserver):
    def __init__(self) -> None:
        self.events = []
        self.asked = []
        self.resolved = []
        self.titles = []

    def event(self, event) -> None:
        self.events.append(event)

    def request_asked(self, request) -> None:
        self.asked.append(request)

    def request_resolved(self, kind: str, external_id: str, reply) -> None:
        self.resolved.append((kind, external_id, reply))

    def title(self, title: str) -> None:
        self.titles.append(title)


class _DummySession:
    def __init__(self) -> None:
        self.session_id = "ses_1"
        self.cwd = Path(".")
        self._lock = threading.Lock()
        self._alive = True
        self.last_used = 0.0
        self.on_idle_title = None
        self.on_idle_tool_update = None
        self.sent: list[tuple[str, object, object]] = []
        self.lock_held_on_send: list[bool] = []
        self.client = self

    def alive(self) -> bool:
        return self._alive

    def send_result(self, rpc_id, result) -> None:
        self.lock_held_on_send.append(self._lock.locked())
        self.sent.append(("result", rpc_id, result))

    def send_error(self, rpc_id, code: int, message: str) -> None:
        self.lock_held_on_send.append(self._lock.locked())
        self.sent.append(("error", rpc_id, (code, message)))


class AcpTurnRunnerAndPermissionsFixesTest(unittest.TestCase):
    def test_deliver_releases_lock_before_io_and_observer_and_preserves_pending_on_invalid_option(self):
        from towaflow.agents.acp.turn_runner import AcpTurnRunner

        session = _DummySession()
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]
        state = AcpTurnState("ses_1")
        state.pending["t1:10"] = (10, "permission", {"once": "opt_once", "reject": "opt_reject"})

        lock_held_in_observer: list[bool] = []

        class _CheckingObserver(_RecordingObserver):
            def request_resolved(self, kind: str, external_id: str, reply) -> None:
                lock_held_in_observer.append(session._lock.locked())
                super().request_resolved(kind, external_id, reply)

        observer = _CheckingObserver()
        runner._state = state
        runner._observer = observer

        with self.assertRaises(AdapterError):
            runner.deliver("permission", "t1:10", "nonexistent_option")
        # Invalid option must not pop the pending request so the caller can retry.
        self.assertIn("t1:10", state.pending)
        self.assertEqual(session.sent, [])

        runner.deliver("permission", "t1:10", "once")
        self.assertNotIn("t1:10", state.pending)
        self.assertEqual(session.lock_held_on_send, [False])
        self.assertEqual(lock_held_in_observer, [False])
        self.assertEqual(
            session.sent,
            [("result", 10, {"outcome": {"outcome": "selected", "optionId": "opt_once"}})],
        )
        self.assertEqual(observer.resolved, [("permission", "t1:10", "once")])

    def test_handle_agent_request_declines_immediately_when_cancelled(self):
        session = _DummySession()
        state = AcpTurnState("ses_1")
        observer = _RecordingObserver()
        cancel = threading.Event()
        cancel.set()

        perm_msg = {
            "id": 7,
            "method": "session/request_permission",
            "params": {
                "sessionId": "ses_1",
                "toolCall": {"toolCallId": "c1", "name": "bash", "title": "rm -rf"},
                "options": [{"optionId": "allow", "kind": "allow_once"}],
            },
        }
        handle_agent_request(session, session._lock, state, perm_msg, observer, cancel)  # type: ignore[arg-type]

        q_msg = {
            "id": 8,
            "method": "elicitation/create",
            "params": {
                "sessionId": "ses_1",
                "mode": "form",
                "requestedSchema": {"properties": {"answer": {"type": "string", "title": "Continue?"}}},
            },
        }
        handle_agent_request(session, session._lock, state, q_msg, observer, cancel)  # type: ignore[arg-type]

        self.assertEqual(observer.events, [])
        self.assertEqual(observer.asked, [])
        self.assertEqual(state.pending, {})
        self.assertEqual(
            session.sent,
            [
                ("result", 7, {"outcome": {"outcome": "cancelled"}}),
                ("result", 8, {"action": "decline"}),
            ],
        )

    def test_take_late_titles_processes_tool_updates_and_declines_late_requests(self):
        from towaflow.agents.acp.turn_runner import AcpTurnRunner

        session = _DummySession()
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]
        state = AcpTurnState("ses_1")
        # Simulate a tool started during the turn and tracked in _background_tools.
        state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "tool_call", "toolCallId": "tc_1", "name": "bash", "status": "running"},
                },
            }
        )
        runner._background_tools["tc_1"] = {"call_id": "tc_1", "status": "running"}

        inbox: queue.Queue[tuple[str, object]] = queue.Queue()
        inbox.put(
            (
                "msg",
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "ses_1",
                        "update": {"sessionUpdate": "session_info_update", "title": "Late Title"},
                    },
                },
            )
        )
        inbox.put(
            (
                "msg",
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "ses_1",
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "tc_1",
                            "name": "bash",
                            "status": "completed",
                        },
                    },
                },
            )
        )
        inbox.put(
            (
                "msg",
                {
                    "id": 99,
                    "method": "session/request_permission",
                    "params": {"sessionId": "ses_1", "toolCall": {"toolCallId": "tc_2"}, "options": []},
                },
            )
        )
        inbox.put(
            (
                "msg",
                {
                    "id": 100,
                    "method": "elicitation/create",
                    "params": {"sessionId": "ses_1", "mode": "form"},
                },
            )
        )

        observer = _RecordingObserver()
        runner._take_late_titles(inbox, state, observer)

        self.assertEqual(observer.titles, ["Late Title"])
        self.assertEqual([e.type for e in observer.events], ["agent.tool.completed"])
        self.assertNotIn("tc_1", runner._background_tools)
        self.assertEqual(state.tools["tc_1"], "completed")
        self.assertEqual(
            session.sent,
            [
                ("result", 99, {"outcome": {"outcome": "cancelled"}}),
                ("result", 100, {"action": "decline"}),
            ],
        )

    def test_is_pending_verifies_request_kind(self):
        from towaflow.agents.acp.turn_runner import AcpTurnRunner

        session = _DummySession()
        runner = AcpTurnRunner(session)  # type: ignore[arg-type]
        state = AcpTurnState("ses_1")
        state.pending["t1:1"] = (1, "permission", {"once": "opt"})
        state.pending["t1:2"] = (2, "question", [])
        runner._state = state

        self.assertTrue(runner.is_pending("permission", "t1:1"))
        self.assertFalse(runner.is_pending("question", "t1:1"))
        self.assertTrue(runner.is_pending("question", "t1:2"))
        self.assertFalse(runner.is_pending("permission", "t1:2"))
        self.assertFalse(runner.is_pending("permission", "t1:missing"))


class AcpCapabilitiesAndMapperFixesTest(unittest.TestCase):
    def test_session_capabilities_reject_null_and_false_and_accept_empty_dict_and_true(self):
        for bad in (None, False):
            caps = {"sessionCapabilities": {"resume": bad, "load": bad, "close": bad}}
            self.assertFalse(supports_resume(caps))
            self.assertFalse(supports_load(caps))
            self.assertFalse(supports_close(caps))

        for good in ({}, True, {"extra": 1}):
            caps = {"sessionCapabilities": {"resume": good, "load": good, "close": good}}
            self.assertTrue(supports_resume(caps))
            self.assertTrue(supports_load(caps))
            self.assertTrue(supports_close(caps))

        self.assertTrue(supports_load({"loadSession": True}))
        self.assertFalse(supports_load({"loadSession": False, "sessionCapabilities": {"load": None}}))

        for close_cap, expect_close in ((None, False), (False, False), ({}, True)):
            fake_client = mock.MagicMock()
            fake_client.call.side_effect = [
                {"agentCapabilities": {"sessionCapabilities": {"close": close_cap}}},
                {"sessionId": "ses_1"},
                {},
            ]
            with mock.patch("towaflow.agents.acp.probe.AcpClient", return_value=fake_client):
                res = probe_acp(sys.executable, "", timeout=5.0)
            self.assertTrue(res["ok"])
            close_calls = [c for c in fake_client.call.call_args_list if c.args and c.args[0] == "session/close"]
            if expect_close:
                self.assertEqual(len(close_calls), 1)
                self.assertEqual(close_calls[0], mock.call("session/close", {"sessionId": "ses_1"}, timeout=5.0))
            else:
                self.assertEqual(close_calls, [])

    def test_mapper_on_tool_handles_cancelled_and_single_shot_terminal_status(self):
        state = AcpTurnState("ses_1")
        # Transition from running -> cancelled must emit agent.tool.completed.
        e1 = state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "tool_call", "toolCallId": "c1", "name": "bash", "status": "running"},
                },
            }
        )
        e2 = state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "cancelled"},
                },
            }
        )
        self.assertEqual([e.type for e in e1], ["agent.tool.started"])
        self.assertEqual([e.type for e in e2], ["agent.tool.completed"])

        # Single-shot terminal tool_call (previous is None) must emit agent.tool.completed directly.
        for cid, terminal in (("c2", "completed"), ("c3", "failed"), ("c4", "error"), ("c5", "cancelled")):
            events = state.feed_notification(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "ses_1",
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": cid,
                            "name": "read_file",
                            "status": terminal,
                        },
                    },
                }
            )
            self.assertEqual([e.type for e in events], ["agent.tool.completed"])


class AcpEnvPolicyPropagationTest(unittest.TestCase):
    def test_probe_acp_forwards_env_policy_to_acp_client(self):
        policy = EnvPolicy(mode="inherit", pass_env=("CUSTOM_TOKEN",))
        with (
            mock.patch("towaflow.agents.acp.probe.executables.check"),
            mock.patch("towaflow.agents.acp.probe.AcpClient") as mock_client_cls,
        ):
            client_inst = mock_client_cls.return_value
            client_inst.call.side_effect = [
                {"protocolVersion": 1, "agentCapabilities": {"sessionCapabilities": {"close": False}}},
                {"sessionId": "ses_probe"},
            ]
            res = probe_acp("echo", "", env_policy=policy)

        self.assertTrue(res["ok"])
        self.assertIs(mock_client_cls.call_args.kwargs["env_policy"], policy)

    def test_probe_route_delegates_to_agent_tool_service_and_app_wires_probe_port(self):
        # Exercise the real HTTP route -> AgentToolService -> probe_acp wiring, stubbing only the
        # external executable/ACP client driver boundary.
        from tempfile import TemporaryDirectory

        from towaflow.app import create_app
        from towaflow.initialize import initialize_home

        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            initialize_home(home)
            full_app = create_app(home=home, environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "tok"})
            try:
                with (
                    mock.patch("towaflow.agents.acp.probe.executables.check"),
                    mock.patch("towaflow.agents.acp.probe.AcpClient") as mock_client_cls,
                ):
                    client_inst = mock_client_cls.return_value
                    client_inst.call.side_effect = [
                        {"protocolVersion": 1, "agentCapabilities": {"sessionCapabilities": {"close": False}}},
                        {"sessionId": "ses_route_probe"},
                    ]
                    full_client = TestClient(full_app)
                    full_resp = full_client.post(
                        "/api/v1/agent-tools/probe",
                        json={"command": "echo", "options": "--flag"},
                        headers={"Authorization": "Bearer tok"},
                    )
                self.assertEqual(full_resp.status_code, 200)
                self.assertTrue(full_resp.json()["ok"])
                self.assertEqual(tuple(mock_client_cls.call_args.args[0]), ("echo", "--flag"))
                self.assertIsNotNone(mock_client_cls.call_args.kwargs["registry"])
                self.assertIsInstance(mock_client_cls.call_args.kwargs["env_policy"], EnvPolicy)
            finally:
                full_app.state.database.close()

    def test_standalone_acp_adapter_forwards_env_policy_to_session(self):
        policy = EnvPolicy(mode="inherit")
        pool = AcpSessionPool(env_policy=policy)
        adapter = AcpAdapter(pool=pool)
        self.assertIs(adapter.env_policy, policy)

        prepared = PreparedAcp(
            command="echo",
            options=(),
            prompt="hi",
            cwd=Path("."),
            session_id=None,
            shown="echo",
            owner_key=None,  # forces standalone (non-pooled) AcpSession creation
        )
        observer = _RecordingObserver()
        captured_env_policies: list[object] = []

        class _FakeSession:
            def __init__(self, **kwargs) -> None:
                captured_env_policies.append(kwargs.get("env_policy"))
                self.auth_methods = []

            def start(self, **kwargs) -> None:
                raise RuntimeError("stop after init")

            def stop(self, **kwargs) -> None:
                pass

        with mock.patch("towaflow.agents.acp.adapter.AcpSession", _FakeSession):
            result = adapter.run(prepared, observer)

        self.assertEqual(result.status, "failed")
        self.assertEqual(captured_env_policies, [policy])
        with self.assertRaises(RuntimeError):
            prepared.run(observer)


if __name__ == "__main__":
    unittest.main()
