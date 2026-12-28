"""Shared fixtures and base class for ACP frontend browser scenarios."""

from __future__ import annotations

from tests.support.agents import add_acp_agent
from tests.support.browser import BrowserCase

OFFER = {
    "permission": {
        "id": "1",
        "toolCall": {
            "toolCallId": "c1",
            "name": "run_command",
            "kind": "execute",
            "title": "rm -rf build",
            "rawInput": {"command": "rm -rf build"},
        },
        "options": [
            {"optionId": "once_id", "name": "Once", "kind": "allow_once"},
            {"optionId": "always_id", "name": "Always", "kind": "allow_always"},
            {"optionId": "no_id", "name": "No", "kind": "reject_once"},
        ],
    }
}

# What an ACP Agent gives for a command: the tool's kind and title, and its input (the CLI's own shape).
OFFER_COMMAND = {
    "permission": {
        "id": "1",
        "toolCall": {
            "toolCallId": "c1",
            "name": "bash",
            "kind": "execute",
            "title": "Run npm test",
            "rawInput": {"command": "npm test"},
        },
        "options": [
            {"optionId": "once_id", "name": "Once", "kind": "allow_once"},
            {"optionId": "always_id", "name": "npm *", "kind": "allow_always"},
            {"optionId": "no_id", "name": "No", "kind": "reject_once"},
        ],
    }
}


class AcpChatUiCase(BrowserCase):
    """Shared ACP chat browser setup helpers."""

    count = 0

    def _cleanup_chat(self, workspace: str, number: int) -> None:
        chat = self.app.get(f"/workspaces/{workspace}/chats/{number}")
        if chat["runtime"]["state"] != "idle":
            self.app.call("POST", f"/workspaces/{workspace}/chats/{number}/cancel", {})
            self.app.wait_until(
                lambda: self.app.get(f"/workspaces/{workspace}/chats/{number}")["runtime"]["state"] == "idle",
                f"chat #{number} idle on cleanup",
            )

    def waiting_chat(self, scenario: dict) -> tuple[str, int]:
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-card-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.addCleanup(self._cleanup_chat, name, chat["number"])
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: bool(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/requests")["items"]), "request"
        )
        return name, chat["number"]

    def chat_with(self, scenario: dict, label: str):
        """A Chat whose first message is sent and whose page is open, before the Agent has asked anything."""
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-{label}-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.addCleanup(self._cleanup_chat, name, chat["number"])
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        return name, chat["number"], self.open(f"#/w/{name}/chat/{chat['number']}")
