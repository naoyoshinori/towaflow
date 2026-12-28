"""Shared text, prompt, AGENTS.md, and Workspace file upload size limits."""

from __future__ import annotations

#: Maximum length (Unicode characters) for stored/submitted Markdown and message text fields.
MAX_TEXT_CHARS = 16_000

#: Maximum size for AGENTS.md on both read and write.
AGENTS_MD_MAX_BYTES = 64 * 1024
AGENTS_MD_MAX_CHARS = MAX_TEXT_CHARS

#: Maximum UTF-8 byte length for composed ACP Agent prompts (stdio JSON-RPC).
MAX_ACP_PROMPT_BYTES = 256 * 1024

#: Maximum UTF-8 byte length and character length for composed Command Agent prompts and argv elements.
MAX_COMMAND_PROMPT_BYTES = 64 * 1024
MAX_COMMAND_PROMPT_CHARS = MAX_TEXT_CHARS

#: Maximum size (50 MiB) and per-request count for Workspace-managed file uploads.
MAX_UPLOAD_FILE_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_FILES_PER_REQUEST = 1


def text_length_error(text: str, field: str = "content", *, limit: int = MAX_TEXT_CHARS) -> str | None:
    """Return a validation error message when `text` exceeds `limit` Unicode characters, else None."""
    if len(text) > limit:
        return f"{field} has {len(text)} characters; the limit is {limit}"
    return None
