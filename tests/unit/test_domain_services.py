"""Unit tests for domain services, client preferences, system defaults, requests, and notifier."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import event

from towaflow.database import Database
from towaflow.orchestration.chat_runtime import ChatAgentRuntime
from towaflow.orchestration.notifier import MAX_TARGETS_PER_AREA, ChangeNotifier, stream
from towaflow.services.agent_requests import AgentRequest, AgentRequestService, RequestInvalid
from towaflow.services.chats import ChatService
from towaflow.services.client_preferences import MAX_VALUE_BYTES, ClientPreferenceError, ClientPreferenceService
from towaflow.services.jobs import JobService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_platform, pytest.mark.domain_conversation]


def _AdminPrincipal():
    from towaflow.infra.auth import everything

    return everything("admin")


class DomainServicesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from towaflow.services.database_hooks import install_database_hooks

        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        install_database_hooks(self.database)

    def test_client_preferences_crud_validation_and_size_bounds(self) -> None:
        prefs = ClientPreferenceService(self.database)
        empty = prefs.get_namespace("towaflow.web")
        self.assertEqual(empty.values, {})
        self.assertIsNone(empty.updated_at)

        patched = prefs.patch_namespace("towaflow.web", {"language": "ja", "background_automation": True})
        self.assertEqual(patched.values, {"background_automation": True, "language": "ja"})
        self.assertIsNotNone(patched.updated_at)

        # Explicit null deletes a key in PATCH
        after_null = prefs.patch_namespace("towaflow.web", {"language": None, "theme": "dark"})
        self.assertEqual(after_null.values, {"background_automation": True, "theme": "dark"})

        # PUT replaces the entire namespace map
        replaced = prefs.put_namespace("towaflow.web", {"density": "compact"})
        self.assertEqual(replaced.values, {"density": "compact"})

        # DELETE removes a key idempotently
        prefs.delete_key("towaflow.web", "density")
        prefs.delete_key("towaflow.web", "density")
        self.assertEqual(prefs.get_namespace("towaflow.web").values, {})

        # Validation: bad namespace, bad key, oversized value
        with self.assertRaises(ClientPreferenceError):
            prefs.get_namespace("Bad Namespace!")
        with self.assertRaises(ClientPreferenceError):
            prefs.patch_namespace("towaflow.web", {" spaced ": 1})
        with self.assertRaises(ClientPreferenceError):
            prefs.patch_namespace("towaflow.web", {"big": "x" * (MAX_VALUE_BYTES + 1)})

    def test_request_settlement_appends_structured_request_event_message(self) -> None:
        workspaces = WorkspaceService(self.database)
        chats = ChatService(self.database)
        requests = AgentRequestService(self.database)

        workspaces.create(name="alpha", display_name="Alpha")
        chat = chats.create("alpha", title="Chat 1")
        ws = workspaces.get("alpha")
        req_id = requests.record(
            "chat",
            ws.id,
            chat.id,
            AgentRequest(
                kind="permission",
                session_id="sess-1",
                external_id="ext-1",
                payload={"title": "Run tests", "supports_remember": True},
            ),
            source="acp",
            turn_id="turn-1",
        )

        requests.claim("chat", "alpha", chat.number, req_id, {"decision": "allow_once"})
        requests.complete(req_id)
        # Idempotent: completing again does not duplicate the request_event
        requests.complete(req_id)

        msgs = chats.messages("alpha", chat.number, kind="request_event")
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0].role, "system")
        self.assertEqual(msgs[0].kind, "request_event")
        self.assertEqual(msgs[0].turn_id, "turn-1")
        self.assertEqual(msgs[0].payload["request_id"], req_id)
        self.assertEqual(msgs[0].payload["state"], "resolved")
        self.assertEqual(msgs[0].payload["summary"], "Run tests")

    def test_chat_runtime_state_reflects_idle_and_waiting_input(self) -> None:
        workspaces = WorkspaceService(self.database)
        chats = ChatService(self.database)
        requests = AgentRequestService(self.database)
        runtime = ChatAgentRuntime(self.database, requests=requests)

        ws = workspaces.create(name="alpha", display_name="Alpha")
        chat = chats.create("alpha", title="Chat 1")
        self.assertEqual(
            runtime.runtime_state("alpha", chat.number, chat_id=chat.id),
            {
                "state": "idle",
                "phase": None,
                "active_turn_id": None,
                "open_request_count": 0,
                "has_background_activity": False,
            },
        )
        req_id = requests.record(
            "chat",
            ws.id,
            chat.id,
            AgentRequest(kind="permission", session_id="s1", external_id="e1", payload={"title": "Ask"}),
            source="acp",
            turn_id="t-1",
        )
        self.assertEqual(
            runtime.runtime_state("alpha", chat.number, chat_id=chat.id),
            {
                "state": "waiting_input",
                "phase": None,
                "active_turn_id": None,
                "open_request_count": 1,
                "has_background_activity": False,
            },
        )
        requests.close_open("chat", chat.id, "cancelled")
        self.assertEqual(
            runtime.runtime_state("alpha", chat.number, chat_id=chat.id),
            {
                "state": "idle",
                "phase": None,
                "active_turn_id": None,
                "open_request_count": 0,
                "has_background_activity": False,
            },
        )
        # Request event recorded for cancellation
        events = chats.messages("alpha", chat.number, kind="request_event")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].payload["request_id"], req_id)
        self.assertEqual(events[0].payload["state"], "cancelled")

    def test_agent_request_open_counts_and_open_count(self) -> None:
        workspaces = WorkspaceService(self.database)
        chats = ChatService(self.database)
        tasks = TaskService(self.database)
        queues = QueueService(self.database)
        jobs = JobService(self.database)
        requests = AgentRequestService(self.database)

        ws = workspaces.create(name="alpha", display_name="Alpha")
        c1 = chats.create("alpha", title="Chat 1")
        c2 = chats.create("alpha", title="Chat 2")
        c3 = chats.create("alpha", title="Chat 3")

        # c1: 1 pending + 1 delivery_failed + 1 resolved -> 2 open
        requests.record(
            "chat",
            ws.id,
            c1.id,
            AgentRequest(kind="permission", session_id="s1", external_id="e1", payload={"title": "P1"}),
            source="acp",
        )
        r_fail = requests.record(
            "chat",
            ws.id,
            c1.id,
            AgentRequest(kind="permission", session_id="s1", external_id="e2", payload={"title": "P2"}),
            source="acp",
        )
        requests.claim("chat", "alpha", c1.number, r_fail, {"decision": "allow_once"})
        requests.fail(r_fail)
        r_done = requests.record(
            "chat",
            ws.id,
            c1.id,
            AgentRequest(kind="permission", session_id="s1", external_id="e3", payload={"title": "P3"}),
            source="acp",
        )
        requests.claim("chat", "alpha", c1.number, r_done, {"decision": "allow_once"})
        requests.complete(r_done)

        # c2: cancelled only -> 0 open
        requests.record(
            "chat",
            ws.id,
            c2.id,
            AgentRequest(kind="permission", session_id="s2", external_id="e1", payload={"title": "P4"}),
            source="acp",
        )
        requests.close_open("chat", c2.id, "cancelled")

        statements: list[str] = []

        def record_sql(_connection, _cursor, statement, *_rest) -> None:
            statements.append(statement.lstrip())

        event.listen(self.database._engine, "before_cursor_execute", record_sql)
        try:
            # Empty input issues zero SQL statements
            statements.clear()
            self.assertEqual(requests.open_counts("chat", []), {})
            self.assertEqual(statements, [])

            # Duplicate IDs normalized, zero-count and missing IDs included, single SELECT query
            statements.clear()
            counts = requests.open_counts("chat", [c1.id, c2.id, c1.id, c3.id, 999999])
            self.assertEqual(counts, {c1.id: 2, c2.id: 0, c3.id: 0, 999999: 0})
            selects = [s for s in statements if s.upper().startswith("SELECT")]
            self.assertEqual(len(selects), 1)
        finally:
            event.remove(self.database._engine, "before_cursor_execute", record_sql)

        # Single-item open_count delegates consistently
        self.assertEqual(requests.open_count("chat", c1.id), 2)
        self.assertEqual(requests.open_count("chat", c2.id), 0)
        self.assertEqual(requests.open_count("chat", c3.id), 0)
        self.assertEqual(requests.open_count("chat", 999999), 0)

        # Job owner works identically
        queue = queues.create("alpha", name="Q")
        t1 = tasks.create("alpha", title="T1", content="c")
        t2 = tasks.create("alpha", title="T2", content="c")
        j1 = jobs.create("alpha", task_number=t1.number, queue_number=queue.number)
        j2 = jobs.create("alpha", task_number=t2.number, queue_number=queue.number)
        requests.record(
            "job",
            ws.id,
            j1.id,
            AgentRequest(kind="permission", session_id="sj1", external_id="ej1", payload={"title": "JP1"}),
            source="acp",
        )
        self.assertEqual(requests.open_counts("job", [j1.id, j2.id]), {j1.id: 1, j2.id: 0})
        self.assertEqual(requests.open_count("job", j1.id), 1)
        self.assertEqual(requests.open_count("job", j2.id), 0)

        # Invalid owner raises RequestInvalid
        with self.assertRaises(RequestInvalid):
            requests.open_counts("workspace", [c1.id])
        with self.assertRaises(RequestInvalid):
            requests.open_counts("workspace", [])
        with self.assertRaises(RequestInvalid):
            requests.open_count("workspace", c1.id)

    def test_chat_runtime_states_delegates_open_counts_in_batch(self) -> None:
        workspaces = WorkspaceService(self.database)
        chats = ChatService(self.database)
        requests = AgentRequestService(self.database)
        runtime = ChatAgentRuntime(self.database, requests=requests)

        ws = workspaces.create(name="alpha", display_name="Alpha")
        c1 = chats.create("alpha", title="Chat 1")
        c2 = chats.create("alpha", title="Chat 2")

        self.assertEqual(runtime.runtime_states("alpha", []), {})

        requests.record(
            "chat",
            ws.id,
            c1.id,
            AgentRequest(kind="permission", session_id="s1", external_id="e1", payload={"title": "Ask"}),
            source="acp",
        )
        states = runtime.runtime_states("alpha", [c1, c2])
        self.assertEqual(
            states,
            {
                c1.id: {
                    "state": "waiting_input",
                    "phase": None,
                    "active_turn_id": None,
                    "open_request_count": 1,
                    "has_background_activity": False,
                },
                c2.id: {
                    "state": "idle",
                    "phase": None,
                    "active_turn_id": None,
                    "open_request_count": 0,
                    "has_background_activity": False,
                },
            },
        )

    def test_notifier_emits_public_targets_and_omits_when_over_cap(self) -> None:
        notifier = self.database.notifier = ChangeNotifier()
        workspaces = WorkspaceService(self.database)
        tasks = TaskService(self.database)
        prefs = ClientPreferenceService(self.database)
        workspaces.create(name="alpha", display_name="Alpha")

        async def collect_events() -> dict:
            loop = asyncio.get_running_loop()
            sub = notifier.subscribe(loop)
            gen = stream(
                sub,
                _AdminPrincipal(),
                revision=notifier.revision,
                still_valid=lambda: True,
                is_disconnected=lambda: False,
                window=0.02,
            )

            async def next_matching(predicate):
                for _ in range(10):
                    raw = await anext(gen)
                    for line in raw.splitlines():
                        if line.startswith("data: "):
                            parsed = json.loads(line[6:])
                            if predicate(parsed):
                                return parsed
                raise AssertionError("matching event not received")

            await anext(gen)  # hello
            task = tasks.create("alpha", title="First")
            p1 = await next_matching(lambda d: d.get("workspace") == "alpha" and "tasks" in d.get("areas", []))
            prefs.patch_namespace("towaflow.web", {"theme": "dark"})
            p2 = await next_matching(
                lambda d: d.get("workspace") is None and "client_preferences" in d.get("areas", [])
            )
            # Bulk write > MAX_TARGETS_PER_AREA omits targets for that area
            for i in range(MAX_TARGETS_PER_AREA + 2):
                tasks.create("alpha", title=f"Bulk {i}")
            p3 = await next_matching(lambda d: d.get("workspace") == "alpha" and "tasks" in d.get("areas", []))
            await gen.aclose()
            return {"task_number": task.number, "p1": p1, "p2": p2, "p3": p3}

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            got = asyncio.run(collect_events())
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                got = pool.submit(asyncio.run, collect_events()).result()
        self.assertEqual(got["p1"]["targets"], {"tasks": [got["task_number"]]})
        self.assertEqual(got["p2"]["targets"], {"client_preferences": ["towaflow.web"]})
        self.assertNotIn("targets", got["p3"])


if __name__ == "__main__":
    unittest.main()
