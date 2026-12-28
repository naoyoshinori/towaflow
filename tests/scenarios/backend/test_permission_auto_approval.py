"""The saved permission rules of a Workspace answer permission requests of an ACP Agent without asking, and "Allow
always" saves one. The ACP server is
``tests/support/fake_acp.py``, which writes ``[perm:<optionId>]`` into its answer for the option it was given.

Specification: docs/design/agents.md, docs/workspace-settings.md (Permissions).
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_acp_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_workspace, pytest.mark.domain_platform]

TASK_LIST = "mcp_towaflow_task_list"
ONCE_AND_ALWAYS = [
    {"optionId": "once_id", "name": "Once", "kind": "allow_once"},
    {"optionId": "always_id", "name": "Always", "kind": "allow_always"},
    {"optionId": "no_id", "name": "No", "kind": "reject_once"},
]


def ask(tool_call: dict, options=None) -> dict:
    return {
        "permission": {
            "id": "p1",
            "toolCall": {"toolCallId": "c1", "title": "t", **tool_call},
            "options": options or ONCE_AND_ALWAYS,
        }
    }


def command(text: str) -> dict:
    return ask({"name": "run_command", "kind": "execute", "title": text, "rawInput": {"command": text}})


class AutoApprovalCase(BackendCase):
    def agent(self, request: dict) -> str:
        return add_acp_agent(
            self.app,
            self.unique("auto"),
            {"session_id": "acp_ses_auto", "steps": [{"text": "a "}, request, {"text": " b"}]},
        )

    def workspace_for(self, request: dict, queue_directory: str | None = None) -> tuple[str, str]:
        agent = self.agent(request)
        workspace = self.make_workspace("auto", defaults={"job_preset": self.ensure_preset(agent)})
        if queue_directory:  # the Queue runs its Jobs somewhere else than the Workspace's directory
            self.app.patch(f"/workspaces/{workspace}/queues/1", {"work_directory": queue_directory})
        return workspace, agent

    def run_job(self, workspace: str, agent: str | None = None) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "work", "content": "Do it."})
        body: dict = {"task_number": task["number"], "queue_number": 1}
        if agent:
            body["preset_id"] = self.ensure_preset(agent)
        job = self.app.post(f"/workspaces/{workspace}/jobs", body)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        def finish_job() -> None:
            reqs = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"]
            for req in reqs:
                if req["state"] == "pending":
                    self.app.call(
                        "POST",
                        f"/workspaces/{workspace}/jobs/{job['number']}/requests/{req['id']}/reply",
                        {"decision": "deny"},
                    )
            current = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
            if current["state"] in ("running", "verifying", "user_input_required"):
                self.app.call("POST", f"/workspaces/{workspace}/jobs/{job['number']}/cancel")
            self.app.wait_until(
                lambda: (
                    self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"]
                    in ("completed", "failed", "cancelled")
                ),
                f"job #{job['number']} to finish",
            )
            self.app.wait_until(
                lambda: self.app.get(f"/workspaces/{workspace}/queues/1")["state"] == "stopped",
                f"queue of {workspace} to settle",
            )

        self.addCleanup(finish_job)
        return job

    def run_new(self, request: dict, queue_directory: str | None = None) -> tuple[str, dict]:
        workspace, _ = self.workspace_for(request, queue_directory)
        return workspace, self.run_job(workspace)

    def finished_without_asking(self, workspace: str, job: dict) -> str:
        done = wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"], [])
        self.assertEqual(done["state"], "completed")
        return self.last_text(workspace, job)

    def last_text(self, workspace: str, job: dict) -> str:
        messages = [
            m
            for m in self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
            if m["kind"] not in ("tool_call", "request_event")
        ]
        return messages[-1]["content"]

    def asks(self, workspace: str, job: dict) -> dict:
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "running")
        return self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"][0]

    def answer(self, workspace: str, job: dict, request: dict, decision: str) -> None:
        self.app.post(
            f"/workspaces/{workspace}/jobs/{job['number']}/requests/{request['id']}/reply", {"decision": decision}
        )
        wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

    def rules(self, workspace: str) -> list[dict]:
        return self.app.get(f"/workspaces/{workspace}/permissions")["items"]

    def rule(self, workspace: str, tool_name: str) -> dict:
        return next(r for r in self.rules(workspace) if r["tool_name"] == tool_name)

    def audit(self, workspace: str) -> list[dict]:
        items = self.app.get("/audit?page_size=500")["items"]
        return [
            e for e in items if e["kind"] == "agent_permission.auto_approved" and e["detail"]["workspace"] == workspace
        ]


class ToolsOfTowaFlowTests(AutoApprovalCase):
    def test_the_tools_of_towaflow_are_approved_once_without_a_card_and_audited(self):
        workspace, job = self.run_new(ask({"name": TASK_LIST, "kind": "other"}))

        text = self.finished_without_asking(workspace, job)

        self.assertIn("[perm:once_id]", text)  # "allow once", never the Agent's "allow always"
        [entry] = self.audit(workspace)
        detail = entry["detail"]
        rule = self.rule(workspace, "towaflow:task_list")
        self.assertEqual(
            (detail["rule_id"], detail["rule_kind"], detail["rule_tool_name"], detail["rule"]),
            (rule["id"], "mcp", "towaflow:task_list", rule["label"]),
        )
        self.assertEqual((detail["owner"], detail["job"], detail["tool"]), ("job", job["number"], TASK_LIST))

    def test_a_deleted_rule_asks_again_from_the_next_request(self):
        workspace, agent = self.workspace_for(ask({"name": TASK_LIST, "kind": "other"}))
        self.finished_without_asking(workspace, self.run_job(workspace))
        gone = self.rule(workspace, "towaflow:task_list")
        self.app.call("DELETE", f"/workspaces/{workspace}/permissions/{gone['id']}")

        again = self.run_job(workspace)

        self.assertEqual(self.asks(workspace, again)["state"], "pending")

    def test_the_task_tool_follows_its_own_rule(self):
        call = ask({"name": "mcp_towaflow_task_create", "kind": "other"})
        workspace, job = self.run_new(call)
        self.assertIn("[perm:once_id]", self.finished_without_asking(workspace, job))

        other, other_job = self.run_new(call)
        self.finished_without_asking(other, other_job)
        self.app.call("DELETE", f"/workspaces/{other}/permissions/{self.rule(other, 'towaflow:task_create')['id']}")
        asked = self.run_job(other)

        self.assertEqual(self.asks(other, asked)["state"], "pending")
        self.assertEqual(self.app.get(f"/workspaces/{other}/jobs/{other_job['number']}")["state"], "completed")

    def test_a_command_or_a_similar_name_that_only_borrows_a_tool_name_is_asked(self):
        for call in (
            {"name": "run_command", "kind": "execute", "title": TASK_LIST},
            {"name": TASK_LIST, "kind": "execute", "rawInput": {"command": "x"}},
            {"name": TASK_LIST + "_extra", "kind": "other"},
        ):
            with self.subTest(call=call):
                workspace, job = self.run_new(ask(call))

                self.assertEqual(self.asks(workspace, job)["state"], "pending")

    def test_nothing_is_approved_when_the_agent_offers_no_allow_once(self):
        options = [
            {"optionId": "always_id", "name": "Always", "kind": "allow_always"},
            {"optionId": "no_id", "name": "No", "kind": "reject_once"},
        ]
        workspace, job = self.run_new(ask({"name": TASK_LIST, "kind": "other"}, options))

        request = self.asks(workspace, job)

        self.assertEqual(request["state"], "pending")
        self.assertFalse(request["payload"]["supports_remember"])  # nothing could tell the Agent yes

    def test_a_chat_turn_is_approved_by_the_same_rules(self):
        agent = add_acp_agent(
            self.app,
            self.unique("auto-chat"),
            {"session_id": "acp_ses_auto_chat", "steps": [ask({"name": TASK_LIST, "kind": "other"}), {"text": "done"}]},
        )
        workspace = self.make_workspace("auto-chat")
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.app.post(f"/workspaces/{workspace}/chats/{chat}/messages", {"role": "user", "content": "go"})

        def answered() -> bool:
            messages = [
                m
                for m in self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
                if m["kind"] not in ("tool_call", "request_event")
            ]
            return len(messages) >= 2 and messages[-1]["role"] != "user"

        self.app.wait_until(answered, "the Chat's answer")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"], [])
        self.assertEqual(len(self.audit(workspace)), 1)

    def test_call_mcp_tool_wrapper_for_towaflow_tool_is_auto_approved_by_seeded_rule(self):
        call = ask(
            {
                "name": "call_mcp_tool",
                "kind": "execute",
                "title": "MCP Tool task_create",
                "rawInput": {"ServerName": "towaflow", "ToolName": "task_create", "Arguments": {"title": "t"}},
            }
        )
        workspace, job = self.run_new(call)

        self.assertIn("[perm:once_id]", self.finished_without_asking(workspace, job))
        [entry] = self.audit(workspace)
        self.assertEqual(entry["detail"]["rule_tool_name"], "towaflow:task_create")
        self.assertEqual(entry["detail"]["tool"], "towaflow/task_create")

    def test_call_mcp_tool_wrapper_for_other_mcp_server_can_be_remembered_per_tool(self):
        issue = ask(
            {
                "name": "call_mcp_tool",
                "kind": "execute",
                "title": "MCP Tool create_issue",
                "rawInput": {"ServerName": "github", "ToolName": "create_issue", "Arguments": {"title": "bug"}},
            }
        )
        workspace, _ = self.workspace_for(issue)
        first = self.run_job(workspace)
        req = self.asks(workspace, first)
        self.assertTrue(req["payload"]["supports_remember"])
        self.assertEqual(
            req["payload"]["remember_rule"],
            {"kind": "mcp", "tool_name": "github:create_issue", "match_target": "", "label": "github/create_issue"},
        )
        self.answer(workspace, first, req, "allow_always")

        same = self.run_job(workspace)
        self.assertIn("[perm:once_id]", self.finished_without_asking(workspace, same))

        other_tool = self.agent(
            ask(
                {
                    "name": "call_mcp_tool",
                    "kind": "execute",
                    "title": "MCP Tool delete_repo",
                    "rawInput": {"ServerName": "github", "ToolName": "delete_repo", "Arguments": {}},
                }
            )
        )
        different = self.run_job(workspace, other_tool)
        self.assertEqual(self.asks(workspace, different)["state"], "pending")


class AllowAlwaysTests(AutoApprovalCase):
    def test_allow_always_saves_the_command_and_only_that_command(self):
        workspace, agent = self.workspace_for(command("make test"))
        first = self.run_job(workspace)
        request = self.asks(workspace, first)
        self.assertEqual(request["payload"]["remember_rule"]["match_target"], "make test")

        self.answer(workspace, first, request, "allow_always")

        self.assertIn("[perm:once_id]", self.last_text(workspace, first))  # the Agent is told "allow once"
        [saved] = [r for r in self.rules(workspace) if r["kind"] == "execute"]
        self.assertEqual((saved["tool_name"], saved["match_target"]), ("run_command", "make test"))
        self.assertNotEqual(saved["created_by"], "system")
        self.assertTrue(
            any(e["kind"] == "workspace_permission.created" for e in self.app.get("/audit?page_size=500")["items"])
        )

        same = self.run_job(workspace)
        self.assertIn("[perm:once_id]", self.finished_without_asking(workspace, same))
        [entry] = [e for e in self.audit(workspace) if e["detail"]["rule_kind"] == "execute"]
        self.assertEqual(entry["detail"]["rule_match_target"], "make test")

        other_agent = self.agent(command("make deploy"))
        different = self.run_job(workspace, other_agent)
        self.assertEqual(self.asks(workspace, different)["state"], "pending")

    def test_the_deleted_rule_asks_again(self):
        workspace, agent = self.workspace_for(command("make test"))
        first = self.run_job(workspace)
        self.answer(workspace, first, self.asks(workspace, first), "allow_always")
        saved = next(r for r in self.rules(workspace) if r["kind"] == "execute")
        self.app.call("DELETE", f"/workspaces/{workspace}/permissions/{saved['id']}")

        again = self.run_job(workspace)

        self.assertEqual(self.asks(workspace, again)["state"], "pending")

    def test_allow_once_and_deny_save_nothing(self):
        workspace, agent = self.workspace_for(command("make test"))
        job = self.run_job(workspace)

        self.answer(workspace, job, self.asks(workspace, job), "allow_once")

        self.assertEqual([r for r in self.rules(workspace) if r["kind"] == "execute"], [])

    def test_a_read_is_remembered_for_its_paths_only(self):
        workspace, agent = self.workspace_for(ask({"kind": "read", "locations": [{"path": "notes.txt"}]}))
        first = self.run_job(workspace)
        self.answer(workspace, first, self.asks(workspace, first), "allow_always")
        [saved] = [r for r in self.rules(workspace) if r["kind"] == "read"]
        self.assertEqual(saved["match_target"], '["notes.txt"]')

        same = self.run_job(workspace)
        self.assertIn("[perm:once_id]", self.finished_without_asking(workspace, same))

        other_agent = self.agent(ask({"kind": "read", "locations": [{"path": "secrets.txt"}]}))
        different = self.run_job(workspace, other_agent)
        self.assertEqual(self.asks(workspace, different)["state"], "pending")

    def test_a_change_in_git_or_outside_the_directory_cannot_be_remembered(self):
        outside = str(self.app.work_directory.parent / "elsewhere.txt")
        for path in (".git/hooks/pre-commit", ".towaflow/x", outside):
            with self.subTest(path=path):
                workspace, job = self.run_new(ask({"kind": "edit", "locations": [{"path": path}]}))
                request = self.asks(workspace, job)

                self.assertFalse(request["payload"]["supports_remember"])
                reply = self.app.call(
                    "POST",
                    f"/workspaces/{workspace}/jobs/{job['number']}/requests/{request['id']}/reply",
                    {"decision": "allow_always"},
                )
                self.assertReply(reply, 400, "invalid_request")
                self.assertEqual([r for r in self.rules(workspace) if r["kind"] == "edit"], [])

    def test_an_edit_inside_the_directory_is_remembered(self):
        workspace, job = self.run_new(ask({"kind": "edit", "locations": [{"path": "src/new.py"}]}))
        request = self.asks(workspace, job)
        self.assertTrue(request["payload"]["supports_remember"])

        self.answer(workspace, job, request, "allow_always")

        [saved] = [r for r in self.rules(workspace) if r["kind"] == "edit"]
        self.assertEqual(saved["match_target"], '["src/new.py"]')

    def test_the_directory_of_the_job_is_the_base_not_the_workspaces(self):
        sub = self.app.work_directory / self.unique("jobdir")
        sub.mkdir()

        inside, job = self.run_new(ask({"kind": "edit", "locations": [{"path": str(sub / "a.txt")}]}), str(sub))
        self.assertTrue(self.asks(inside, job)["payload"]["supports_remember"])

        other = self.app.work_directory / "elsewhere.txt"  # inside the Workspace's directory, outside the Job's
        outside, job = self.run_new(ask({"kind": "edit", "locations": [{"path": str(other)}]}), str(sub))
        self.assertFalse(self.asks(outside, job)["payload"]["supports_remember"])

    def test_chat_allow_always_applies_to_same_turn_sequential_and_next_turn_requests(self):
        cmd1 = {
            "permission": {
                "id": "p1",
                "toolCall": {
                    "toolCallId": "c1",
                    "name": "run_command",
                    "kind": "execute",
                    "title": "make check",
                    "rawInput": {"command": "make check"},
                },
                "options": ONCE_AND_ALWAYS,
            }
        }
        cmd2 = {
            "permission": {
                "id": "p2",
                "toolCall": {
                    "toolCallId": "c2",
                    "name": "run_command",
                    "kind": "execute",
                    "title": "make check",
                    "rawInput": {"command": "make check"},
                },
                "options": ONCE_AND_ALWAYS,
            }
        }
        agent = add_acp_agent(
            self.app,
            self.unique("chat-allow-always"),
            {
                "session_id": "acp_ses_chat_aa",
                "turn_steps": [
                    [cmd1, cmd2, {"text": "turn1-done"}],
                    [cmd1, {"text": "turn2-done"}],
                ],
            },
        )
        workspace = self.make_workspace("chat-allow-always")
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.app.post(f"/workspaces/{workspace}/chats/{chat}/messages", {"role": "user", "content": "first"})
        self.app.wait_until(
            lambda: len(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]) == 1,
            "first chat permission card",
        )
        first_req = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"][0]
        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{first_req['id']}/reply",
            {"decision": "allow_always"},
        )

        def has_text(needle: str) -> bool:
            return any(
                needle in m["content"]
                for m in self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
                if m["kind"] == "text"
            )

        self.app.wait_until(lambda: has_text("turn1-done"), "turn 1 to complete with second request auto-approved")
        # Only the first request was recorded; the immediate second request in the same turn was auto-approved.
        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]), 1)
        self.assertEqual(len(self.audit(workspace)), 1)

        # Next turn in the same Chat also auto-approves without asking.
        self.app.post(f"/workspaces/{workspace}/chats/{chat}/messages", {"role": "user", "content": "second"})
        self.app.wait_until(lambda: has_text("turn2-done"), "turn 2 to complete without asking")
        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]), 1)
        self.assertEqual(len(self.audit(workspace)), 2)

    def test_allow_always_auto_approves_other_already_pending_matching_requests_in_same_turn(self):
        same_tool = {
            "toolCallId": "c1",
            "name": "run_command",
            "kind": "execute",
            "title": "pytest -q",
            "rawInput": {"command": "pytest -q"},
        }
        other_tool = {
            "toolCallId": "c3",
            "name": "run_command",
            "kind": "execute",
            "title": "ruff check .",
            "rawInput": {"command": "ruff check ."},
        }
        agent = add_acp_agent(
            self.app,
            self.unique("chat-parallel-pending"),
            {
                "session_id": "acp_ses_chat_parallel",
                "steps": [
                    {
                        "permissions": [
                            {"id": "p1", "toolCall": same_tool},
                            {"id": "p2", "toolCall": {**same_tool, "toolCallId": "c2"}},
                            {"id": "p3", "toolCall": other_tool},
                        ]
                    },
                    {"text": "all-done"},
                ],
            },
        )
        workspace = self.make_workspace("chat-parallel")
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.app.post(f"/workspaces/{workspace}/chats/{chat}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: len(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]) == 3,
            "all three parallel permission requests to be pending",
        )
        reqs = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
        self.assertEqual([r["state"] for r in reqs], ["pending", "pending", "pending"])

        # Approving #1 with allow_always must automatically resolve #2 (same command) while leaving #3 pending.
        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{reqs[0]['id']}/reply",
            {"decision": "allow_always"},
        )
        self.app.wait_until(
            lambda: (
                [r["state"] for r in self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]]
                == ["resolved", "resolved", "pending"]
            ),
            "matching pending request #2 to auto-resolve while #3 stays pending",
        )
        entries = self.audit(workspace)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["detail"]["rule_match_target"], "pytest -q")

        # Answer #3 so the turn finishes cleanly.
        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{reqs[2]['id']}/reply",
            {"decision": "allow_once"},
        )
        self.app.wait_until(
            lambda: any(
                "all-done" in m["content"]
                for m in self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
                if m["kind"] == "text"
            ),
            "turn to complete",
        )
