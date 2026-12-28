"""permissions.handle_agent_request: what is answered by itself and what is asked."""

from __future__ import annotations

import threading
import unittest

import pytest

from towaflow.agents.acp.client import AcpError
from towaflow.agents.acp.mapper import AcpTurnState
from towaflow.agents.acp.permissions import handle_agent_request
from towaflow.agents.contract import TurnObserver

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation, pytest.mark.quick]


class FakeClient:
    def __init__(self, failing=False):
        self.results: list = []
        self.errors: list = []
        self.failing = failing

    def send_result(self, rpc_id, result):
        if self.failing:
            raise AcpError("closed")
        self.results.append((rpc_id, result))

    def send_error(self, rpc_id, code, message):
        self.errors.append((rpc_id, code, message))


class Observer(TurnObserver):
    def __init__(self, rule=None, breaks=False, fails_recording=False):
        self.rule = rule
        self.breaks = breaks
        self.fails_recording = fails_recording
        self.events: list = []
        self.asked: list = []

    def auto_approve(self, request):
        if self.breaks:
            raise RuntimeError("the rule check failed")
        return self.rule

    def event(self, event):
        self.events.append(event.type)

    def request_asked(self, request):
        if self.fails_recording:
            raise RuntimeError("could not record")
        self.asked.append(request.external_id)


PERMISSION = {
    "id": "p1",
    "method": "session/request_permission",
    "params": {
        "sessionId": "ses_1",
        "toolCall": {"toolCallId": "c1", "name": "bash", "kind": "execute", "title": "ls"},
        "options": [
            {"optionId": "yes", "kind": "allow_once"},
            {"optionId": "no", "kind": "reject_once"},
        ],
    },
}


class HandleAgentRequestTests(unittest.TestCase):
    def setUp(self):
        self.lock = threading.Lock()
        self.state = AcpTurnState("ses_1")
        self.client = FakeClient()

    def handle(self, message, observer, cancel=None):
        handle_agent_request(self.client, self.lock, self.state, message, observer, cancel)

    def test_a_request_that_matches_a_rule_is_answered_once_and_not_asked(self):
        observer = Observer(rule="Run command: ls")

        self.handle(PERMISSION, observer)

        self.assertEqual(self.client.results, [("p1", {"outcome": {"outcome": "selected", "optionId": "yes"}})])
        self.assertEqual(observer.asked, [])
        self.assertNotIn("agent.request.asked", observer.events)
        self.assertEqual(self.state.pending, {})

    def test_a_request_that_matches_no_rule_is_asked_and_stays_pending(self):
        observer = Observer(rule=None)

        self.handle(PERMISSION, observer)

        self.assertEqual(self.client.results, [])
        self.assertEqual(len(observer.asked), 1)
        self.assertIn("agent.request.asked", observer.events)
        self.assertEqual(list(self.state.pending), observer.asked)

    def test_a_failing_rule_check_asks_instead_of_approving(self):
        observer = Observer(breaks=True)

        self.handle(PERMISSION, observer)

        self.assertEqual(self.client.results, [])
        self.assertEqual(len(observer.asked), 1)

    def test_a_turn_being_cancelled_approves_nothing(self):
        cancel = threading.Event()
        cancel.set()
        observer = Observer(rule="Run command: ls")

        self.handle(PERMISSION, observer, cancel)

        self.assertEqual(self.client.results, [("p1", {"outcome": {"outcome": "cancelled"}})])
        self.assertEqual(observer.asked, [])
        self.assertEqual(self.state.pending, {})

    def test_without_an_allow_once_option_nothing_is_approved(self):
        message = {
            **PERMISSION,
            "params": {**PERMISSION["params"], "options": [{"optionId": "no", "kind": "reject_once"}]},
        }
        observer = Observer(rule="Run command: ls")

        self.handle(message, observer)

        self.assertEqual(self.client.results, [])
        self.assertEqual(len(observer.asked), 1)

    def test_a_request_that_cannot_be_recorded_is_cancelled_and_forgotten(self):
        observer = Observer(fails_recording=True)

        self.handle(PERMISSION, observer)

        self.assertEqual(self.client.results, [("p1", {"outcome": {"outcome": "cancelled"}})])
        self.assertEqual(self.state.pending, {})

    def test_an_unsupported_method_is_answered_with_an_error(self):
        self.handle({"id": "x1", "method": "fs/read_text_file", "params": {}}, Observer())

        self.assertEqual(self.client.errors, [("x1", -32601, "Method not supported: fs/read_text_file")])

    def test_a_form_request_is_declined(self):
        form = {"id": "e1", "method": "elicitation/create", "params": {"mode": "form", "requestedSchema": {}}}

        self.handle(form, Observer())

        self.assertEqual(self.client.results, [("e1", {"action": "decline"})])

    def test_an_agent_that_has_gone_does_not_break_the_approval(self):
        self.client.failing = True

        self.handle(PERMISSION, Observer(rule="Run command: ls"))

        self.assertEqual(self.state.pending, {})


class AllowAlwaysSerializationTests(unittest.TestCase):
    """Allow always must finish saving its rule before a concurrent auto_approve check in the same turn reads the DB."""

    def test_concurrent_auto_approve_waits_until_allow_always_rule_is_saved(self):
        import tempfile
        from pathlib import Path

        from towaflow.agents.contract import AdapterError, AgentProtocolRequest
        from towaflow.database import Database
        from towaflow.database.tables import ChatRow, ConversationRow, WorkspaceRow
        from towaflow.infra.clock import now_utc
        from towaflow.initialize import initialize_home
        from towaflow.orchestration.agent_turns import AgentTurns, build_turn_recorder
        from towaflow.services.agent_requests import AgentRequestService, DeliveryFailed

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        initialize_home(home)
        db = Database(home / "towaflow.db")
        self.addCleanup(db.close)
        with db.transaction() as session:
            ws = WorkspaceRow(name="ws", display_name="WS", created_at=now_utc())
            session.add(ws)
            session.flush()
            conv = ConversationRow(workspace_id=ws.id, kind="chat")
            session.add(conv)
            session.flush()
            chat = ChatRow(
                workspace_id=ws.id,
                conversation_id=conv.id,
                number=1,
                title="CHAT#1",
                created_at=now_utc(),
                updated_at=now_utc(),
            )
            session.add(chat)
            session.flush()
            workspace_id, chat_id = ws.id, chat.id

        requests = AgentRequestService(db)
        turns = AgentTurns(requests)
        tool_call = {
            "toolCallId": "c1",
            "name": "run_command",
            "kind": "execute",
            "title": "pytest",
            "rawInput": {"command": "pytest"},
        }
        second_req = AgentProtocolRequest("permission", "t1:p2", "ses_1", {}, tool_call=tool_call)
        seen_second: list[str | None] = []
        second_done = threading.Event()

        class RacingAdapter:
            issues_session_id = True
            request_source = "acp"
            uses_session_credentials = False

            def __init__(self, *, fail: bool = False):
                self.fail = fail
                self.recorder = None

            def ensure_runnable(self, agent):
                pass

            def prepare(self, turn):
                raise NotImplementedError

            def is_pending(self, kind, external_id):
                return True

            def deliver(self, kind, external_id, reply):
                if self.fail:
                    raise AdapterError("boom")
                # Simulate the ACP agent firing a second identical request immediately upon receiving send_result,
                # before observer.request_resolved / requests.complete has committed the saved rule.
                assert self.recorder is not None

                def probe():
                    seen_second.append(self.recorder.auto_approve(second_req))
                    second_done.set()

                threading.Thread(target=probe, daemon=True).start()
                threading.Event().wait(0.05)

        adapter = RacingAdapter()
        key = ("chat", "ws", 1)
        channel = turns.open(key, adapter)
        recorder = build_turn_recorder(
            channel,
            requests,
            workspace_id=workspace_id,
            workspace_name="ws",
            owner="chat",
            owner_id=chat_id,
            number=1,
            cwd=home,
            agent_name="test-acp",
        )
        turns.attach_recorder(key, recorder)
        adapter.recorder = recorder
        first_req = AgentProtocolRequest(
            "permission",
            "t1:p1",
            "ses_1",
            {
                "permission": "run_command",
                "supports_remember": True,
                "remember_rule": {
                    "kind": "execute",
                    "tool_name": "run_command",
                    "match_target": "pytest",
                    "label": "Run command: pytest",
                },
            },
            tool_call=tool_call,
        )
        recorder.request_asked(first_req)
        req_id = requests.list("chat", "ws", 1)[0].id

        turns.reply(key, req_id, {"decision": "allow_always"})
        self.assertTrue(second_done.wait(timeout=2.0))
        self.assertEqual(seen_second, ["Run command: pytest"])

        # Delivery failure releases the lock cleanly and leaves no rule saved for another command.
        failing_adapter = RacingAdapter(fail=True)
        fail_channel = turns.open(key, failing_adapter)
        fail_recorder = build_turn_recorder(
            fail_channel,
            requests,
            workspace_id=workspace_id,
            workspace_name="ws",
            owner="chat",
            owner_id=chat_id,
            number=1,
            cwd=home,
            agent_name="test-acp",
        )
        turns.attach_recorder(key, fail_recorder)
        other_tool = {
            "toolCallId": "c3",
            "name": "run_command",
            "kind": "execute",
            "title": "make clean",
            "rawInput": {"command": "make clean"},
        }
        fail_req = AgentProtocolRequest(
            "permission",
            "t2:p1",
            "ses_1",
            {
                "permission": "run_command",
                "supports_remember": True,
                "remember_rule": {
                    "kind": "execute",
                    "tool_name": "run_command",
                    "match_target": "make clean",
                    "label": "Run command: make clean",
                },
            },
            tool_call=other_tool,
        )
        fail_recorder.request_asked(fail_req)
        fail_id = requests.list("chat", "ws", 1)[-1].id
        with self.assertRaises(DeliveryFailed):
            turns.reply(key, fail_id, {"decision": "allow_always"})
        self.assertIsNone(
            fail_recorder.auto_approve(AgentProtocolRequest("permission", "t2:p2", "ses_1", {}, tool_call=other_tool))
        )


if __name__ == "__main__":
    unittest.main()
