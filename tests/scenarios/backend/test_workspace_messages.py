"""Thin-client message forwarding, explicit templates, seeded Knowledge instructions, and Queue directories.

The ``echo`` Agent answers with the prompt it was given and the ``cwd`` Agent with the directory it ran in, so
both are read back through the conversation of the Chat or the Job.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.agents import add_chat_agent, wait_for_job
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_workspace]


class MessageCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_chat_agent(cls.app, "echo-agent", "echo")
        add_chat_agent(cls.app, "cwd-agent", "cwd")

    def make_workspace_here(self, **fields) -> tuple[str, Path]:
        name = self.unique("msg")
        folder = self.app.work_directory / name
        folder.mkdir()
        defaults = dict(fields.pop("defaults", None) or {})
        if "default_workflow_name" in fields:
            defaults["workflow"] = fields.pop("default_workflow_name")
        for old_key, role in (
            ("default_chat_agent_name", "chat_preset"),
            ("default_job_agent_name", "job_preset"),
        ):
            if old_key in fields:
                agent_name = fields.pop(old_key)
                defaults[role] = self.ensure_preset(agent_name) if agent_name is not None else None
        create_body: dict = {"name": name, "display_name": name.upper(), "work_directory": str(folder)}
        self.app.post("/workspaces", create_body)
        queue_patch = {}
        if defaults.get("job_preset") is not None:
            queue_patch["preset_id"] = defaults["job_preset"]
        if defaults.get("workflow") is not None:
            queue_patch["workflow_name"] = defaults["workflow"]
        if queue_patch:
            self.app.patch(f"/workspaces/{name}/queues/1", queue_patch)
        return name, folder

    def run_job(self, workspace: str, **fields) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Build", "content": "Do it"})
        job = self.app.post(
            f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1, **fields}
        )
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "completed")
        return job

    def job_messages(self, workspace: str, job: dict) -> list[dict]:
        return self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]

    def chat_messages(self, path: str) -> list[dict]:
        return self.app.get(path)["items"]


class ChatMessageTests(MessageCase):
    def test_chat_sends_user_text_unmodified_without_implicit_instructions(self):
        workspace, _ = self.make_workspace_here()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "echo-agent"})
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        for count, text in enumerate(("first", "second"), start=1):
            self.app.post(path, {"role": "user", "content": text})
            self.app.wait_until(lambda c=count: len(self.chat_messages(path)) >= c * 2, "the reply")
            self.app.wait_until(lambda: self.chat_messages(path)[-1]["role"] == "assistant", "the reply")

        messages = self.chat_messages(path)
        self.assertEqual([m["content"] for m in messages if m["role"] == "user"], ["first", "second"])
        self.assertEqual(
            [m["content"] for m in messages if m["role"] == "assistant"],
            ["echo: first", "echo: second"],
        )

    def test_explicit_instructions_are_prepended_and_stored_as_instruction_messages(self):
        workspace, _ = self.make_workspace_here()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "echo-agent"})
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        self.app.post(
            path,
            {
                "role": "user",
                "content": "hello",
                "instructions": [
                    "Intro\n\nGUIDE 1",
                    "Style\n\nGUIDE 2",
                ],
            },
        )
        self.app.wait_until(lambda: len(self.chat_messages(path)) >= 4, "the reply")
        messages = self.chat_messages(path)
        self.assertEqual(
            (messages[0]["kind"], messages[0]["content"], messages[0]["payload"]),
            ("instruction", "Intro\n\nGUIDE 1", None),
        )
        self.assertEqual(
            (messages[1]["kind"], messages[1]["content"], messages[1]["payload"]),
            ("instruction", "Style\n\nGUIDE 2", None),
        )
        self.assertEqual((messages[2]["kind"], messages[2]["content"]), ("text", "hello"))
        self.assertEqual(messages[3]["content"], "echo: Intro\n\nGUIDE 1\n\nStyle\n\nGUIDE 2\n\nhello")

    def test_more_than_three_instructions_are_rejected(self):
        workspace, _ = self.make_workspace_here()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "echo-agent"})
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        refused = self.app.call(
            "POST",
            path,
            {
                "role": "user",
                "content": "hello",
                "instructions": [f"G{i}" for i in range(4)],
            },
        )
        self.assertEqual(refused.status, 400)
        self.assertEqual(self.chat_messages(path), [])

    def test_a_message_that_is_over_the_limit_only_with_instructions_says_so(self):
        workspace, _ = self.make_workspace_here()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "echo-agent"})
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        refused = self.app.call(
            "POST",
            path,
            {
                "role": "user",
                "content": "x" * 14000,
                "instructions": ["C" * 3100],
            },
        )

        self.assertEqual(refused.status, 503)
        message = refused.data["error"]["message"]
        self.assertIn("64 KiB", message)
        self.assertIn("your text (14000 bytes)", message)
        self.assertEqual(self.chat_messages(path), [])


class JobMessageTests(MessageCase):
    def test_job_sends_task_text_unmodified_without_implicit_instructions(self):
        workspace, _ = self.make_workspace_here(default_job_agent_name="echo-agent")

        job = self.run_job(workspace)

        first, reply = self.job_messages(workspace, job)[:2]
        self.assertEqual((first["role"], first["content"]), ("user", "Build\n\nDo it"))
        self.assertEqual((reply["role"], reply["content"]), ("assistant", "echo: Build\n\nDo it"))
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/1")["title"], "Build")

    def test_seeded_instruction_knowledge_items_exist(self):
        presets = self.app.get("/knowledge?type=preset&limit=100")["items"]
        instructions = self.app.get("/knowledge?type=instruction&limit=100")["items"]
        preset_titles = {item["title"]: item for item in presets}
        inst_titles = {item["title"]: item for item in instructions}
        for title in ("Chat Instructions", "Task Instructions"):
            self.assertIn(title, preset_titles)
            self.assertIsNone(preset_titles[title]["favorited_at"])
            full = self.app.get(f"/knowledge/{preset_titles[title]['id']}")
            self.assertTrue(full["content"].strip(), title)
        for title in ("Task Generation Instructions", "Retrospective Instructions"):
            self.assertIn(title, inst_titles)
            self.assertIsNotNone(inst_titles[title]["favorited_at"])
            full = self.app.get(f"/knowledge/{inst_titles[title]['id']}")
            self.assertTrue(full["content"].strip(), title)


class SelectionTests(MessageCase):
    def test_a_job_keeps_the_preset_chosen_for_it_when_the_queue_preset_changes(self):
        workspace, _ = self.make_workspace_here(default_job_agent_name="cwd-agent")
        cwd_preset = self.ensure_preset("cwd-agent")
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "T", "content": ""})
        job = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "preset_id": cwd_preset},
        )
        self.assertEqual(job["preset"]["id"], cwd_preset)

        self.app.patch(f"/workspaces/{workspace}/queues/1", {"preset_id": self.ensure_preset("echo-agent")})
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "completed")

        reply = self.job_messages(workspace, job)[1]["content"]
        self.assertFalse(reply.startswith("echo:"), reply)  # the cwd Agent ran, not the new Queue preset

    def test_each_chat_keeps_its_own_agent_selection(self):
        workspace, _ = self.make_workspace_here()
        first = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "echo-agent"})
        second = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "cwd-agent"})

        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/chats/{first['number']}")["agent_tool"]["name"], "echo-agent"
        )
        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/chats/{second['number']}")["agent_tool"]["name"], "cwd-agent"
        )

    def test_a_queue_exposes_preset_and_workflow_fields(self):
        workspace = self.make_workspace()

        queue = self.app.get(f"/workspaces/{workspace}/queues/1")

        self.assertIn("preset", queue)
        self.assertIn("workflow", queue)


class QueueDirectoryTests(MessageCase):
    def test_a_job_runs_in_its_queue_directory_and_keeps_its_logs_there(self):
        workspace, folder = self.make_workspace_here(default_job_agent_name="cwd-agent")
        other = folder / "other"
        (other / "sub").mkdir(parents=True)
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"work_directory": "other/../other"})

        job = self.run_job(workspace)

        self.assertEqual(self.job_messages(workspace, job)[1]["content"].strip(), str(other.resolve()))
        self.assertTrue((other / ".towaflow" / "logs" / workspace / str(job["number"]) / "summary.json").is_file())
        # Changing the Queue later does not move where this Job's logs are read from.
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"work_directory": None})
        summary = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")
        self.assertIn("completed", summary["text"])

    def test_a_relative_queue_directory_needs_a_workspace_directory(self):
        workspace = self.unique("nodir")
        self.app.post("/workspaces", {"name": workspace, "display_name": "N"})
        self.app.patch(
            f"/workspaces/{workspace}/queues/1",
            {"work_directory": "sub", "preset_id": self.ensure_preset("cwd-agent")},
        )
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "T", "content": ""})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})

        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        failed = wait_for_job(self.app, workspace, job["number"], "failed")
        self.assertEqual(failed["exec_result"], "error")  # the Agent never ran: there is no directory to run it in

    def test_an_absolute_queue_directory_needs_no_workspace_directory_and_a_blank_one_means_the_workspaces(
        self,
    ):
        workspace = self.unique("abs")
        folder = self.app.work_directory / workspace
        folder.mkdir()
        self.app.post("/workspaces", {"name": workspace, "display_name": "A"})
        self.app.patch(
            f"/workspaces/{workspace}/queues/1",
            {"work_directory": str(folder), "preset_id": self.ensure_preset("cwd-agent")},
        )

        job = self.run_job(workspace)

        self.assertEqual(self.job_messages(workspace, job)[1]["content"].strip(), str(folder.resolve()))
        self.app.patch(f"/workspaces/{workspace}", {"work_directory": str(folder)})
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"work_directory": "  "})
        again = self.run_job(workspace)
        self.assertEqual(self.job_messages(workspace, again)[1]["content"].strip(), str(folder.resolve()))
