"""The tool calls of one Agent turn, kept in the conversation as messages with the role `tool`.

A call is written when it finishes: one row per call, its `created_at` the time the call finished (strictly after any
preceding flushed assistant text), so confirmed items stack in confirmation order. Only what is safe to show is stored:
the tool's name, a short title and the status, as the JSON text `{"call_id", "tool", "title", "status"}`, and, when the
Agent gave them, `"input"` (the start of the request) and `"output"` (the end of the result), each cut short and with
secrets masked. A call still running is kept in memory only; the turn's channel shows it (including sanitized `"input"`,
without `"output"`) to live and reconnecting browsers. A turn that ends leaves no call running: what was not finished is
written with the status `ended`.
"""

from __future__ import annotations

import json
import logging
import threading

from datetime import datetime, timedelta, UTC

from ..infra.clock import now_utc
from ..database import Database
from ..database.tables import MessageRow
from ..infra.redaction import redact_text

INPUT_LINES, INPUT_CHARS = 20, 2000  # a request keeps its first lines: the command, the path, the query
OUTPUT_LINES, OUTPUT_CHARS = 30, 4000  # a result keeps its last lines: the summary, the exit code, the error
ELLIPSIS = "…"


def _next_ms(ts: str) -> str:
    """Return an ISO-8601 UTC millisecond timestamp strictly 1ms after ``ts``."""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(UTC) + timedelta(milliseconds=1)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    except ValueError:
        return now_utc()


def keep_head(text: str) -> str:
    """The first `INPUT_LINES` lines and `INPUT_CHARS` characters, with an ellipsis after what was cut."""
    lines = text.splitlines()
    cut = len(lines) > INPUT_LINES
    text = "\n".join(lines[:INPUT_LINES])
    if len(text) > INPUT_CHARS:
        text, cut = text[:INPUT_CHARS], True
    return text + ("\n" + ELLIPSIS if cut else "")


def sanitize_tool_input(text: str) -> str:
    """Mask secrets and keep only the head of a tool request for live events and persistence."""
    return keep_head(redact_text(text))


def keep_tail(text: str) -> str:
    """The last `OUTPUT_LINES` lines and `OUTPUT_CHARS` characters, with an ellipsis before what was cut."""
    lines = text.splitlines()
    cut = len(lines) > OUTPUT_LINES
    text = "\n".join(lines[-OUTPUT_LINES:])
    if len(text) > OUTPUT_CHARS:
        text, cut = text[-OUTPUT_CHARS:], True
    return (ELLIPSIS + "\n" if cut else "") + text


logger = logging.getLogger(__name__)

FINISHED = ("completed", "failed", "error", "cancelled")


class ToolLog:
    def __init__(self, database: Database, conversation_id: int, *, turn_id: str | None = None) -> None:
        self.database, self.conversation_id, self.turn_id = database, conversation_id, turn_id
        self._lock = threading.Lock()
        self._open: dict[str, dict] = {}  # call ID -> {"call_id", "tool", "title", "status", "started"}

    def open_calls(self) -> list[dict]:
        """The calls that run now, as the live events show them (sanitized input, no start time or output)."""
        with self._lock:
            result: list[dict] = []
            for call in self._open.values():
                item = {k: v for k, v in call.items() if k not in ("started", "input", "output")}
                if call.get("input"):
                    item["input"] = sanitize_tool_input(call["input"])
                result.append(item)
            return result

    def record(self, data: dict, *, min_created_at: str | None = None) -> None:
        """Take a tool event; a finishing status persists the call using its completion timestamp."""
        call_id = str(data.get("call_id") or "")
        if not call_id:
            return
        title = data.get("title") if isinstance(data.get("title"), str) and data["title"] else None
        status = str(data.get("status") or "pending")
        with self._lock:
            call = self._open.get(call_id)
            if call is None:
                call = self._open[call_id] = {
                    "call_id": call_id,
                    "tool": str(data.get("tool") or "tool")[:200],
                    "title": title,
                    "status": status,
                    "started": now_utc(),
                }
            else:
                call["status"] = status
                if title:
                    call["title"] = title
            for side in ("input", "output"):
                if isinstance(data.get(side), str) and data[side]:
                    call[side] = data[side]
            finished = status in FINISHED
            if finished:
                del self._open[call_id]
        if finished:
            finished_at = now_utc()
            if min_created_at is not None and finished_at <= min_created_at:
                finished_at = _next_ms(min_created_at)
            self._write(call, created_at=finished_at)

    def close(self, status: str = "ended") -> None:
        """Write what is still open with `status`: no call is left running once the turn has ended."""
        with self._lock:
            calls, self._open = list(self._open.values()), {}
        for call in calls:
            self._write({**call, "status": status}, created_at=now_utc())

    def _write(self, call: dict, *, created_at: str | None = None) -> None:
        saved = {key: call[key] for key in ("call_id", "tool", "title", "status")}
        if call.get("input"):
            saved["input"] = sanitize_tool_input(call["input"])
        if call.get("output"):
            saved["output"] = keep_tail(redact_text(call["output"]))
        payload = json.dumps(saved, ensure_ascii=False)
        row = MessageRow(
            conversation_id=self.conversation_id,
            turn_id=self.turn_id,
            role="tool",
            kind="tool_call",
            content="",
            payload=payload,
            created_at=created_at or now_utc(),
        )
        try:
            with self.database.transaction() as session:
                session.add(row)
        except Exception:  # the Chat or Job may be gone; the live view still shows the call
            logger.exception("could not record a tool call")


def upsert_idle_tool_call(database: Database, conversation_id: int, data: dict) -> bool:
    """Persist an idle (post-end_turn) tool_call_update by updating the matching tool_call row or inserting one."""
    call_id = str(data.get("call_id") or "")
    if not call_id:
        return False
    status = str(data.get("status") or "pending")
    title = data.get("title") if isinstance(data.get("title"), str) and data["title"] else None
    tool_name = str(data.get("tool") or "tool")[:200]
    from sqlalchemy import select

    try:
        with database.transaction() as session:
            rows = session.scalars(
                select(MessageRow)
                .where(MessageRow.conversation_id == conversation_id, MessageRow.kind == "tool_call")
                .order_by(MessageRow.id.desc())
                .limit(100)
            ).all()
            existing_row = None
            existing_payload: dict | None = None
            for row in rows:
                if not row.payload:
                    continue
                try:
                    parsed = json.loads(row.payload)
                except (TypeError, ValueError):
                    continue
                if isinstance(parsed, dict) and parsed.get("call_id") == call_id:
                    existing_row = row
                    existing_payload = parsed
                    break

            if existing_row is not None and existing_payload is not None:
                merged = dict(existing_payload)
                merged["status"] = status
                if title:
                    merged["title"] = title
                if tool_name and not merged.get("tool"):
                    merged["tool"] = tool_name
                if isinstance(data.get("input"), str) and data["input"]:
                    merged["input"] = sanitize_tool_input(data["input"])
                if isinstance(data.get("output"), str) and data["output"]:
                    merged["output"] = keep_tail(redact_text(data["output"]))
                existing_row.payload = json.dumps(merged, ensure_ascii=False)
                return True

            saved: dict[str, object] = {
                "call_id": call_id,
                "tool": tool_name,
                "title": title,
                "status": status,
            }
            if isinstance(data.get("input"), str) and data["input"]:
                saved["input"] = sanitize_tool_input(data["input"])
            if isinstance(data.get("output"), str) and data["output"]:
                saved["output"] = keep_tail(redact_text(data["output"]))
            session.add(
                MessageRow(
                    conversation_id=conversation_id,
                    turn_id=None,
                    role="tool",
                    kind="tool_call",
                    content="",
                    payload=json.dumps(saved, ensure_ascii=False),
                    created_at=now_utc(),
                )
            )
            return True
    except Exception:
        logger.exception("could not record an idle tool call update")
        return False
