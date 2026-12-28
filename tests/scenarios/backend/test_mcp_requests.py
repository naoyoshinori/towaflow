"""A Command Agent calls `towaflow mcp` for Tasks and Knowledge.

The dummy Agent (``tests/e2e/agents/agent.py``, mode ``mcp-work``) starts the real ``towaflow mcp`` server over stdio
with the MCP SDK's client, as an Agent CLI does, and calls its tools. The Daemon is a real subprocess, so the Turn
credential travels the whole way: Daemon, the Agent's environment, the MCP server, the Daemon again.
"""

from __future__ import annotations

import pytest

from tests.scenarios.backend.test_jobs import JobCase
from tests.support.agents import add_agent, add_chat_agent, wait_for_job

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation]

ALL_MCP_TOOLS = (
    "knowledge_create,knowledge_get,knowledge_list,knowledge_update,task_create,task_get,task_list,task_update"
)


class McpCase(JobCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "mcp-work", "mcp-work")

    def answer_text(self, workspace: str, job: dict) -> str:
        messages = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        return "\n".join(m["content"] for m in messages if m["role"] == "assistant")


class McpToolTests(McpCase):
    """The Task and Knowledge tools of `towaflow mcp`."""

    def lines(self, workspace: str, job: dict) -> dict[str, str]:
        text = self.answer_text(workspace, job)
        return dict(line.split(": ", 1) if ": " in line else (line, "") for line in text.splitlines() if ":" in line)

    def test_an_agent_lists_reads_creates_and_updates_tasks_and_knowledge(self):
        workspace = self.workspace_with_queues("mcp-work")
        other = self.make_workspace("untouched-tasks")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        said = self.lines(workspace, job)

        self.assertEqual(said["tools"], ALL_MCP_TOOLS)
        self.assertIn("Created Task #", said["task"])
        self.assertIn("v1", said["task"])
        self.assertIn("Agent task", said["task_list"])
        self.assertIn("Do it", said["task_get"])
        self.assertIn("Updated Task #", said["task_update"])
        self.assertIn("in_progress", said["task_update"])
        self.assertIn("v2", said["task_update"])
        self.assertTrue(said["task_stale"].startswith("ERROR"), said["task_stale"])
        self.assertIn("version v2", said["task_stale"])
        self.assertIn("in_progress", said["task_stale"])

        tasks = self.app.get(f"/workspaces/{workspace}/tasks")["items"]
        self.assertTrue(
            any(t["title"] == "Agent task" and t["status"] == "in_progress" and t["version"] == 2 for t in tasks)
        )
        self.assertEqual(
            self.app.get(f"/workspaces/{other}/tasks")["items"], []
        )  # the Task went to this Workspace only

        self.assertIn("Created Knowledge #", said["made"])
        self.assertIn("Agent proc", said["list"])
        self.assertIn("Steps", said["get"])
        self.assertIn("Updated Knowledge #", said["k_update"])
        self.assertIn("v2", said["k_update"])
        self.assertTrue(said["k_stale"].startswith("ERROR"), said["k_stale"])
        self.assertIn("version v2", said["k_stale"])
        self.assertIn("Updated steps", said["k_stale"])
        self.assertTrue(said["bad"].startswith("ERROR"))

        kid = int(said["made"].split("#")[1].split()[0])
        stored = self.app.get(f"/knowledge/{kid}")
        self.assertEqual(stored["title"], "Agent proc")
        self.assertEqual(stored["content"], "Updated steps")
        self.assertEqual(stored["version"], 2)

    def test_a_chat_turn_creates_and_updates_a_task_in_its_own_workspace(self):
        folder = self.app.work_directory / self.unique("mcp-chat")
        folder.mkdir()
        name = self.unique("mcp-chat")
        add_chat_agent(self.app, "mcp-work-chat", "mcp-work")
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name.upper(),
                "work_directory": str(folder),
            },
        )
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "mcp-work-chat"})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})

        self.app.wait_until(
            lambda: any(
                t["title"] == "Agent task" and t["status"] == "in_progress"
                for t in self.app.get(f"/workspaces/{name}/tasks")["items"]
            ),
            "the Chat's updated Task",
        )
        task = next(t for t in self.app.get(f"/workspaces/{name}/tasks")["items"] if t["title"] == "Agent task")
        self.assertEqual(task["chat_number"], chat["number"])

    def test_the_task_and_knowledge_routes_accept_only_a_turn_credential(self):
        for token in (None, "not-a-credential"):
            for method, path, body in (
                ("GET", "/agent-turn/tasks", None),
                ("GET", "/agent-turn/tasks/1", None),
                ("POST", "/agent-turn/tasks", {"title": "x"}),
                ("PATCH", "/agent-turn/tasks/1", {"expected_version": 1, "title": "y"}),
                ("GET", "/agent-turn/knowledge", None),
                ("GET", "/agent-turn/knowledge/1", None),
                ("POST", "/agent-turn/knowledge", {"type": "note", "title": "x", "content": "y"}),
                ("PATCH", "/agent-turn/knowledge/1", {"expected_version": 1, "title": "y"}),
            ):
                self.assertEqual(self.app.call(method, path, body, token=token).status, 401, (method, path))

    def test_the_removed_turn_routes_are_gone(self):
        for method, path, body in (
            ("GET", "/agent-turn/memory", None),
            ("PUT", "/agent-turn/memory", {"content": "x", "expected_version": 0}),
            ("POST", "/agent-turn/memory/append", {"text": "x"}),
            ("POST", "/agent-turn/requests", {"kind": "question", "question": "hello?"}),
            ("GET", "/agent-turn/requests/1", None),
        ):
            status = self.app.call(method, path, body, token="x").status
            self.assertIn(status, (404, 405), (method, path))  # a route that exists answers 401 to a wrong credential
