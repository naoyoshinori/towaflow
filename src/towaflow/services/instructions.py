"""Prompt composition helper."""

from __future__ import annotations


def compose(*parts: str | None) -> str:
    """Join the parts that are set with a blank line. The last part (the person's or the Task's text) is kept as it
    is; a configured message that is empty adds nothing."""
    *messages, original = parts
    used = [message for message in messages if message and message.strip()]
    return "\n\n".join([*used, original]) if original else "\n\n".join(used)
