"""Map ACP JSON-RPC notifications and permission requests into normalized TowaFlow events and requests."""

from __future__ import annotations

import json
import secrets
from pathlib import PurePath
from typing import Any

from ..contract import AgentEvent, AgentProtocolRequest
from ...infra.permission_policy import extract_permission_rule
from ...execution.process_runner import MAX_RETAINED_BYTES

_METADATA_LIMIT = 4000
_PART_ID = "acp_text"
TERMINAL_TOOL_STATES = frozenset({"completed", "failed", "error", "cancelled"})


def _safe(value: Any, depth: int = 0) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if depth >= 4:
        return None
    if isinstance(value, list):
        return [_safe(item, depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        return {str(key): _safe(item, depth + 1) for key, item in list(value.items())[:50]}
    return str(value)


_TOOL_TEXT_LIMIT = 40_000  # what is held in memory for one side of a call; the saved text is cut much shorter


def _tool_text(value: Any, *, head: bool) -> str:
    """The text of a tool's request or result: a string as it is, ACP content blocks by their text, anything else as
    JSON. Too long a text keeps its first part (a request) or its last (a result)."""
    if value is None:
        return ""
    if isinstance(value, list):
        parts = []
        for item in value:
            block = item.get("content") if isinstance(item, dict) and isinstance(item.get("content"), dict) else item
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(item, dict) and item.get("type") == "diff" and isinstance(item.get("path"), str):
                parts.append(f"diff: {item['path']}")
        text = "\n".join(parts)
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(_safe(value), ensure_ascii=False, indent=2)
    return text[:_TOOL_TEXT_LIMIT] if head else text[-_TOOL_TEXT_LIMIT:]


def permission_payload(
    params: dict[str, Any],
    *,
    cwd: PurePath | str | None = None,
    container_mode: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return `(display_payload, wire_to_option_id)` from ACP `session/request_permission` params.

    "Allow always" is kept by TowaFlow (a saved rule of the Workspace), so the Agent is only ever told "allow once":
    a request can be remembered when it names a rule exactly and the Agent offers "allow once"."""
    raw_tool = params.get("toolCall")
    tool: dict[str, Any] = raw_tool if isinstance(raw_tool, dict) else {}
    raw_options = params.get("options")
    options: list[Any] = raw_options if isinstance(raw_options, list) else []

    wire_map: dict[str, str] = {}
    for option in options:
        if not isinstance(option, dict):
            continue
        opt_id = option.get("optionId")
        kind = option.get("kind")
        if not isinstance(opt_id, str) or not opt_id:
            continue
        if kind == "allow_once" and "once" not in wire_map:
            wire_map["once"] = opt_id
        elif kind == "reject_once" and "reject" not in wire_map:
            wire_map["reject"] = opt_id
        elif kind == "reject_always":
            wire_map.setdefault("reject", opt_id)

    raw_locations = tool.get("locations")
    locations: list[Any] = raw_locations if isinstance(raw_locations, list) else []
    patterns = [
        str(loc["path"]) for loc in locations[:50] if isinstance(loc, dict) and isinstance(loc.get("path"), str)
    ]
    title = str(tool.get("title") or "")[:500]
    if not patterns and title:
        patterns = [title]

    raw_meta: dict[str, Any] = {}
    if title:
        raw_meta["title"] = title
    if isinstance(tool.get("kind"), str) and tool["kind"]:
        raw_meta["kind"] = tool["kind"]
    if "rawInput" in tool and tool["rawInput"] is not None:
        raw_meta["input"] = _safe(tool["rawInput"])
    metadata = _safe(raw_meta)
    if len(json.dumps(metadata, ensure_ascii=False)) > _METADATA_LIMIT:
        metadata = {"title": title[:200], "truncated": True} if title else {"truncated": True}

    tool_name = str(tool.get("name") or tool.get("kind") or title or "permission")
    call_id = tool.get("toolCallId")
    rule = extract_permission_rule(tool, cwd=cwd, container_mode=container_mode) if "once" in wire_map else None
    payload = {
        "permission": tool_name,
        "patterns": patterns,
        "metadata": metadata,
        "call_id": str(call_id) if call_id else None,
        "supports_remember": rule is not None,
        "remember_rule": None
        if rule is None
        else {
            "kind": rule.kind,
            "tool_name": rule.tool_name,
            "match_target": rule.match_target,
            "label": rule.label,
        },
    }
    return payload, wire_map


def _choice_list(schema: dict[str, Any]) -> list[tuple[str, str]] | None:
    """`(value, label)` pairs of a JSON Schema enum (`oneOf` / `anyOf` of `const`+`title`, or `enum`), or None."""
    for key in ("oneOf", "anyOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            pairs = [
                (str(item["const"]), str(item.get("title") or "").strip() or str(item["const"]))
                for item in options
                if isinstance(item, dict) and "const" in item
            ]
            if pairs:
                return pairs
    values = schema.get("enum")
    if isinstance(values, list) and values:
        names = schema.get("enumNames")
        names = names if isinstance(names, list) and len(names) == len(values) else values
        return [(str(value), str(name)) for value, name in zip(values, names, strict=True)]
    return None


def question_payload(params: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """`(display_payload, fields)` from ACP `elicitation/create` params in form mode, or None when TowaFlow cannot
    show it (another mode, no fields, too many fields). `fields` remembers how to turn the person's answers back into
    the form's `content`: the property key, its kind, the value of each choice and the key of its free-text twin."""
    if params.get("mode", "form") != "form":
        return None
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict) or not properties:
        return None
    questions: list[dict[str, Any]] = []
    fields: list[dict[str, Any]] = []
    for key, prop in properties.items():
        if not isinstance(prop, dict) or (key.endswith("_other") and key[: -len("_other")] in properties):
            continue  # the free-text twin of another field
        title = str(prop.get("title") or prop.get("description") or "").strip()[:4000] or key
        kind = prop.get("type")
        multiple = kind == "array"
        raw_items = prop.get("items")
        choices = _choice_list(raw_items if multiple and isinstance(raw_items, dict) else prop)
        if kind == "boolean":
            choices = [("true", "Yes"), ("false", "No")]
        twin = f"{key}_other" if f"{key}_other" in properties else None
        question: dict[str, Any] = {
            "question": title,
            "choices": [{"label": label[:500], "description": ""} for _value, label in (choices or [])[:50]],
            "multiple": multiple,
            "custom": not choices or twin is not None,
        }
        questions.append(question)
        fields.append(
            {
                "key": key,
                "type": kind,
                "multiple": multiple,
                "choices": {label[:500]: value for value, label in (choices or [])[:50]},
                "other": twin,
            }
        )
        if len(questions) > 10:
            return None
    if not questions:
        return None
    return {"questions": questions}, fields


def question_content(fields: list[dict[str, Any]], answers: list[list[str]]) -> dict[str, Any]:
    """The form `content` for the person's answers (one list of strings per question)."""
    content: dict[str, Any] = {}
    for field, given in zip(fields, answers, strict=False):
        picked = [field["choices"][value] for value in given if value in field["choices"]]
        typed = [value for value in given if value not in field["choices"]]
        if field["type"] == "boolean" and picked:
            content[field["key"]] = picked[0] == "true"
        elif field["multiple"]:
            if picked or field["other"] is None:
                content[field["key"]] = picked or typed
            else:
                content[field["other"]] = typed[0]
        elif picked:
            content[field["key"]] = picked[0]
        elif typed:
            text = typed[0]
            if field["other"] is not None:
                content[field["other"]] = text
            elif field["type"] in ("integer", "number"):
                try:
                    content[field["key"]] = int(text) if field["type"] == "integer" else float(text)
                except ValueError:
                    content[field["key"]] = text
            else:
                content[field["key"]] = text
        if picked and typed and field["other"] is not None:
            content[field["other"]] = typed[0]
    return content


def clean_title(value: Any) -> str | None:
    """A session title as the Agent sent it: the first non-empty line, trimmed, with control characters turned into
    gaps. None when it is not text or nothing is left (a `null` or blank title is how an Agent says it has none yet)."""
    if not isinstance(value, str):
        return None
    for line in value.splitlines():
        line = " ".join("".join(ch if ch.isprintable() else " " for ch in line).split())  # a control character is a gap
        if line:
            return line
    return None


NOTICE_LIMIT = 500  # characters of a notice kept as the reason of a failed turn


class AcpTurnState:
    """Tracks one ACP turn's output, tool calls, and open permission requests."""

    def __init__(
        self,
        session_id: str,
        *,
        max_retained_bytes: int = MAX_RETAINED_BYTES,
        cwd: PurePath | str | None = None,
        container_mode: bool = False,
        part_id: str = _PART_ID,
    ) -> None:
        self.session_id = session_id
        self.cwd = cwd  # where the turn runs: a request that names a path is judged against it
        self.container_mode = container_mode
        self.part_id = part_id
        self.turn_id = secrets.token_hex(6)
        self.max_retained_bytes = max_retained_bytes
        self.replay_mode = False
        self.title: str | None = None  # the Agent's last `session_info_update` title, cleaned (see `clean_title`)
        self._after_notice = False  # the last text chunk was a notice of the Agent's own trouble
        self._ending_notice: str | None = (
            None  # the notice the text ends with: nothing, not even a tool call, came after it
        )
        self._last_chunk = ""
        self.auth_methods: list[Any] = []  # `authMethods` of `initialize`, for a sign-in hint
        self._parts: list[str] = []
        self._kept_bytes = 0
        self.truncated = False
        self.tools: dict[str, str] = {}
        self.tool_meta: dict[str, dict[str, str]] = {}  # call ID -> remembered `tool` name and `title`
        self.tool_data: dict[
            str, dict[str, str]
        ] = {}  # call ID -> what the call was given (`input`) and returned (`output`)
        #: external ID -> (RPC ID, kind, how to answer): the option map of a permission, the fields of a question
        self.pending: dict[str, tuple[Any, str, Any]] = {}

    @property
    def text(self) -> str:
        return "".join(self._parts)

    def _session_update(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        """The `update` of a `session/update` notification for this session, or None (also while a session is being
        replayed)."""
        if self.replay_mode or raw.get("method") != "session/update":
            return None
        params = raw.get("params")
        if not isinstance(params, dict) or params.get("sessionId") not in (None, self.session_id):
            return None
        update = params.get("update")
        return update if isinstance(update, dict) else None

    def feed_title(self, raw: dict[str, Any]) -> str | None:
        """The title of a `session_info_update` notification, cleaned, when it is a new one; None otherwise. It does
        not change the turn's text or tool calls, so it is also fit for a notification that arrives after the turn's
        answer."""
        update = self._session_update(raw)
        if update is None or update.get("sessionUpdate") != "session_info_update":
            return None
        title = clean_title(update.get("title"))
        if title is None or title == self.title:
            return None
        self.title = title
        return title

    def feed_notification(self, raw: dict[str, Any]) -> list[AgentEvent]:
        update = self._session_update(raw)
        if update is None:
            return []
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            return self._on_text_chunk(update)
        if kind in ("tool_call", "tool_call_update"):
            return self._on_tool(update)
        return []

    def _on_text_chunk(self, update: dict[str, Any]) -> list[AgentEvent]:
        content = update.get("content")
        if not isinstance(content, dict) or content.get("type") != "text":
            return []
        chunk = content.get("text")
        if not isinstance(chunk, str) or not chunk:
            return []
        # An Agent reports its own trouble ("⚠ API error ...") in the same stream as its answer, with no break between
        # them; the notice is set apart so that it does not run into the text around it.
        notice = chunk.lstrip().startswith("⚠")
        if chunk.strip():
            self._ending_notice = chunk.strip() if notice else None
        if (
            (notice or self._after_notice)
            and self._last_chunk
            and not self._last_chunk.endswith("\n\n")
            and not chunk.startswith("\n")
        ):
            chunk = "\n\n" + chunk
        self._after_notice = notice
        self._last_chunk = chunk
        self._retain(chunk)
        return [AgentEvent("agent.text.delta", {"part_id": self.part_id, "text": chunk})]

    def _retain(self, chunk: str) -> None:
        if self.truncated:
            return
        encoded_len = len(chunk.encode("utf-8"))
        if self._kept_bytes + encoded_len <= self.max_retained_bytes:
            self._parts.append(chunk)
            self._kept_bytes += encoded_len
            return
        room = self.max_retained_bytes - self._kept_bytes
        self._parts.append(chunk.encode("utf-8")[:room].decode("utf-8", errors="ignore"))
        self._kept_bytes = self.max_retained_bytes
        self.truncated = True

    def trailing_notice(self) -> str | None:
        """The notice of its own trouble ("⚠ Individual quota reached.") that the Agent's turn ended on, or None.

        Some Agents end a turn normally (`end_turn`) after such a notice instead of answering with an error. It counts
        only as the last text of the turn: a later text, or any tool call, means the Agent went on (a retry that
        worked), and a notice is not looked for in the text of an answer. A chunk of text is a paragraph of its own
        (the text after a notice never continues it), as `_on_text_chunk` shows it."""
        return self._ending_notice[:NOTICE_LIMIT] if self._ending_notice else None

    def _on_tool(self, update: dict[str, Any]) -> list[AgentEvent]:
        call_id = str(update.get("toolCallId") or "")
        if not call_id:
            return []
        self._ending_notice = None  # the Agent went on after the notice
        status = str(update.get("status") or "pending")
        prev_input = self.tool_data.get(call_id, {}).get("input")
        self._take_tool_data(call_id, update)
        input_changed = self.tool_data.get(call_id, {}).get("input") != prev_input
        meta = self.tool_meta.setdefault(call_id, {})
        raw_tool = update.get("name") or update.get("kind")
        if raw_tool:
            meta["tool"] = str(raw_tool)
        if isinstance(update.get("title"), str) and update["title"]:
            meta["title"] = update["title"][:200]
        previous = self.tools.get(call_id)
        if previous == status and (status in TERMINAL_TOOL_STATES or not input_changed):
            return []
        self.tools[call_id] = status
        if status in TERMINAL_TOOL_STATES:
            event_type = "agent.tool.completed"
        elif previous is None:
            event_type = "agent.tool.started"
        else:
            event_type = "agent.tool.updated"
        tool_name = meta.get("tool") or "tool"
        data: dict[str, Any] = {"call_id": call_id, "tool": tool_name, "status": status}
        if meta.get("title"):
            data["title"] = meta["title"]
        data.update(self.tool_data.get(call_id, {}))  # input is sanitized for live SSE; both are persisted on finish
        return [AgentEvent(event_type, data)]

    def _take_tool_data(self, call_id: str, update: dict[str, Any]) -> None:
        """Keep the latest request and result of a call: an update may bring either one, and later than the status."""
        kept = self.tool_data.setdefault(call_id, {})
        text = _tool_text(update.get("rawInput"), head=True)
        if text:
            kept["input"] = text
        text = _tool_text(update.get("rawOutput"), head=False) or _tool_text(update.get("content"), head=False)
        if text:
            kept["output"] = text

    def feed_request(self, raw: dict[str, Any]) -> AgentProtocolRequest | None:
        """Turn an Agent-to-Client permission request or form elicitation into an `AgentProtocolRequest`,
        keeping its RPC ID for the reply. None when it is something else, or an elicitation TowaFlow cannot show."""
        method = raw.get("method")
        if method not in ("session/request_permission", "elicitation/create"):
            return None
        params = raw.get("params")
        if not isinstance(params, dict) or params.get("sessionId") not in (None, self.session_id):
            return None
        rpc_id = raw.get("id")
        if rpc_id is None:
            return None
        # Prefix with per-turn ID so resumed turns (same ACP sessionId) never collide on (session_id, external_id).
        external_id = f"{self.turn_id}:{rpc_id}"
        if method == "elicitation/create":
            asked = question_payload(params)
            if asked is None:
                return None
            payload, fields = asked
            self.pending[external_id] = (rpc_id, "question", fields)
            return AgentProtocolRequest("question", external_id, self.session_id, payload)
        payload, wire_map = permission_payload(params, cwd=self.cwd, container_mode=self.container_mode)
        self.pending[external_id] = (rpc_id, "permission", wire_map)
        tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else None
        return AgentProtocolRequest("permission", external_id, self.session_id, payload, tool_call)
