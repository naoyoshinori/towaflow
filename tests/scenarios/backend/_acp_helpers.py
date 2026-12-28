"""Shared helpers and base test case for ACP backend scenario suites."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.support.agents import add_acp_agent
from tests.support.app import BackendCase


def read_calls(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [json.loads(line)["method"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def temporary_file(case: unittest.TestCase, stem: str) -> Path:
    folder = Path(tempfile.mkdtemp(prefix=f"towaflow-{stem}-"))
    case.addCleanup(shutil.rmtree, folder, True)  # the scenario's folder goes when the scenario ends
    return folder / "calls.jsonl"


def tool_of(message: dict) -> dict:
    """A `tool_call` row's payload is the call dict: call_id, tool, title, status."""
    return message["payload"]


class AcpChatCase(BackendCase):
    """Shared setup helpers for ACP chat scenario tests."""

    def bare_workspace(self, agent: str) -> tuple[str, Path]:
        name = self.unique("acp-chat")
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name.upper(),
                "work_directory": str(folder),
            },
        )
        return name, folder

    def say(self, workspace: str, chat: int, text: str):
        return self.app.call(
            "POST", f"/workspaces/{workspace}/chats/{chat}/messages", {"role": "user", "content": text}
        )

    def wait_messages(self, workspace: str, chat: int, count: int) -> list[dict]:
        found: list[dict] = []

        def done() -> bool:
            # what was said; the Agent's tool calls and request events are rows of their own
            found[:] = [
                m
                for m in self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
                if m["kind"] not in ("tool_call", "request_event")
            ]
            return len(found) >= count and found[-1]["role"] != "user"

        self.app.wait_until(done, f"{count} messages in Chat #{chat}")
        return found

    def titled_chat(self, scenario: dict, **chat_fields) -> tuple[str, dict]:
        """A Chat of an ACP Agent that runs ``scenario``; it has said one message and has the reply."""
        agent = add_acp_agent(self.app, self.unique("acp-title"), {"session_id": "acp_ses_title", **scenario})
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent, **chat_fields})
        self.say(workspace, chat["number"], "hello")
        self.wait_messages(workspace, chat["number"], 2)
        return workspace, chat

    def title_of(self, workspace: str, chat: dict) -> str:
        return self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["title"]

    def open_request(self, workspace: str, chat: int) -> dict:
        found: list[dict] = []

        def asked() -> bool:
            found[:] = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
            return bool(found)

        self.app.wait_until(asked, "the request")
        return found[0]

    FILENAME_FORM = {
        "type": "object",
        "properties": {
            "q1": {
                "type": "string",
                "title": "Which output filename do you prefer?",
                "oneOf": [{"const": "1", "title": "output.txt"}, {"const": "2", "title": "result.txt"}],
            },
            "q1_other": {"type": "string", "title": "Other"},
        },
    }

    def ask_form(self, name: str, schema: dict, **step) -> tuple[str, int, Path]:
        calls = temporary_file(self, name)
        agent = add_acp_agent(
            self.app,
            self.unique(name),
            {"session_id": f"{name}_1", "steps": [{"elicitation": {"schema": schema, **step}}, {"text": " done"}]},
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "ask")
        return workspace, chat, calls

    def notice_chat(self, steps: list[dict]) -> tuple[str, int]:
        agent = add_acp_agent(self.app, self.unique("acp-quota"), {"session_id": "acp_quota_1", "steps": steps})
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "hi")
        return workspace, chat
