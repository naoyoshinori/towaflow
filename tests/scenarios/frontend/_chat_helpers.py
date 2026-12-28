"""Shared fixtures and base class for Chat frontend browser journeys."""

from __future__ import annotations

from tests.support.agents import add_acp_agent, add_chat_agent
from tests.support.browser import BrowserCase

MARKDOWN = """Show:

# Big heading

- first item

| a | b |
|---|---|
| 1 | 2 |

[the docs](https://example.com/docs)

<img src=x onerror="window.__xss = 1">

<script>window.__xss = 2</script>

**bold words**"""


class ChatJourneyCase(BrowserCase):
    """Shared chat agents and workspace reply helper."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.call("DELETE", "/agent-tools/antigravity-cli")
        add_chat_agent(cls.app, "echo-agent", "echo")
        add_chat_agent(cls.app, "stream-agent", "stream")
        add_chat_agent(cls.app, "work-agent", "mcp-work")
        add_acp_agent(
            cls.app,
            "work-ask-agent",
            {
                "session_id": "acp_work_ask",
                "steps": [
                    {"call_mcp_knowledge": {"type": "note", "title": "Held note", "content": "x"}},
                    {
                        "elicitation": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "keep": {
                                        "type": "string",
                                        "title": "Keep going?",
                                        "oneOf": [{"const": "yes", "title": "yes"}, {"const": "no", "title": "no"}],
                                    }
                                },
                            }
                        }
                    },
                ],
            },
        )

    def chat_with_reply(self, name: str, text: str = "hello") -> int:
        """A Chat that has one question and the Agent's reply, made through the API."""
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})["number"]
        self.app.post(f"/workspaces/{name}/chats/{number}/messages", {"role": "user", "content": text})
        self.app.wait_until(
            lambda: any(
                m["role"] == "assistant" for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            ),
            "the Agent's reply",
        )
        return number
