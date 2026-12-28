"""Which permission requests of an ACP Agent can be remembered and matched: the saved rules of a Workspace.

Pure functions: no database, no adapter. A rule is what a person agreed to with "Allow always": a kind, a tool name and
what it is about (``match_target``). A new request is answered without asking only when a saved rule matches it exactly,
and a request that is too vague or too dangerous to name exactly has no rule: it can be allowed once, never always.

The decision is made from the Agent's own ``toolCall`` (not from the text TowaFlow shows the person) and fails
closed: anything missing, unreadable or unclear means "no rule" (None).
"""

from __future__ import annotations

import contextlib
import json
import posixpath
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

# The tools TowaFlow injects (`towaflow mcp`) under the names the Agent CLIs give MCP tools.
WORK_TOOL_KEYS = (
    "task_list",
    "task_get",
    "task_create",
    "task_update",
    "knowledge_list",
    "knowledge_get",
    "knowledge_create",
    "knowledge_update",
)
_BUILTIN_KEYS = frozenset(WORK_TOOL_KEYS)
_TOOL_PREFIXES = ("mcp_towaflow_", "mcp__towaflow__", "towaflow/")
_BUILTIN_TOOLS = {f"{prefix}{key}": key for prefix in _TOOL_PREFIXES for key in _BUILTIN_KEYS}
_MCP_META_TOOL = "call_mcp_tool"
_COMMAND_KEYS = ("command", "CommandLine", "cmd")
_FILE_KINDS = frozenset({"read", "search", "edit", "delete", "move"})
_CHANGING_FILE_KINDS = frozenset({"edit", "delete", "move"})
_PROTECTED = frozenset({".git", ".towaflow"})  # compared in lower case: a case-insensitive disk is no way around it
_MAX_PATHS = 50
_MAX_COMMAND = 1000
_MAX_NAME = 200

# The kinds a rule can have: `mcp` is an MCP tool (including TowaFlow's seeded tools); the others are ACP tool kinds.
PERMISSION_RULE_KINDS = ("mcp", "read", "search", "edit", "delete", "move", "execute", "fetch", "think", "other")

_BUILTIN_LABELS = {
    "task_list": "List Tasks",
    "task_get": "Read a Task",
    "task_create": "Create a Task",
    "task_update": "Update a Task",
    "knowledge_list": "List Knowledge",
    "knowledge_get": "Read Knowledge",
    "knowledge_create": "Create Knowledge",
    "knowledge_update": "Update Knowledge",
}


@dataclass(frozen=True)
class PermissionRuleSpec:
    kind: str
    tool_name: str
    match_target: str
    label: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.tool_name, self.match_target)


def builtin_tool_name(key: str) -> str:
    """The name a rule gives to a tool of TowaFlow, whichever way the Agent CLI spells it."""
    return f"towaflow:{key}"


def default_permission_rules() -> list[PermissionRuleSpec]:
    """The rules a new Workspace starts with: TowaFlow's own tools. They can be removed in the Permissions list."""
    return [PermissionRuleSpec("mcp", builtin_tool_name(key), "", _BUILTIN_LABELS[key]) for key in WORK_TOOL_KEYS]


def permission_tool_label(tool_call: Any) -> str:
    """Short identifier of an ACP ``toolCall`` for audit and daemon logs."""
    if not isinstance(tool_call, dict):
        return ""
    raw_name = tool_call.get("name")
    if isinstance(raw_name, str) and raw_name.strip() == _MCP_META_TOOL:
        mcp = _mcp_call_target(tool_call)
        if mcp is not None:
            return f"{mcp[0]}/{mcp[1]}"[:_MAX_NAME]
    return str(tool_call.get("name") or tool_call.get("kind") or "")[:_MAX_NAME]


def extract_permission_rule(
    tool_call: Any,
    *,
    cwd: PurePath | str | None,
    container_mode: bool = False,
) -> PermissionRuleSpec | None:
    """The rule "Allow always" would save for this ACP ``toolCall``, or None when it cannot be named exactly (or must
    not be remembered). ``cwd`` is the directory the turn runs in (a Job's Queue may override the Workspace's; in
    Docker mode ``cwd`` is the container's negotiated POSIX working directory and ``container_mode`` switches path
    normalization to pure POSIX semantics without touching the host filesystem)."""
    if not isinstance(tool_call, dict):
        return None
    kind = tool_call.get("kind")
    kind = kind if isinstance(kind, str) else None
    raw_name = tool_call.get("name")
    raw_name = raw_name.strip() if isinstance(raw_name, str) else ""

    if raw_name == _MCP_META_TOOL or raw_name in _BUILTIN_TOOLS:
        mcp = _mcp_call_target(tool_call)
        if mcp is None:
            return None  # malformed meta-tool or spoofed command/file call must never fall back to a broad rule
        return _mcp_rule(*mcp)

    if raw_name.startswith("mcp__"):
        mcp = _mcp_call_target(tool_call)
        if mcp is not None:
            return _mcp_rule(*mcp)

    if kind == "execute":
        command = _command(tool_call)
        if command is None:
            return None
        return PermissionRuleSpec(
            "execute", (raw_name or "execute")[:_MAX_NAME], command, f"Run command: {command[:200]}"
        )

    if kind in _FILE_KINDS:
        paths = _paths(tool_call, cwd, changing=kind in _CHANGING_FILE_KINDS, container_mode=container_mode)
        if paths is None:
            return None
        label = f"{kind.capitalize()}: {', '.join(paths[:3])}"
        return PermissionRuleSpec(
            kind, (raw_name or kind)[:_MAX_NAME], json.dumps(paths, ensure_ascii=False), label[:400]
        )

    if raw_name:
        return PermissionRuleSpec(kind or "other", raw_name[:_MAX_NAME], "", raw_name[:_MAX_NAME])
    return None


def _mcp_rule(server: str, tool: str) -> PermissionRuleSpec:
    if server == "towaflow" and tool in _BUILTIN_KEYS:
        return PermissionRuleSpec("mcp", builtin_tool_name(tool), "", _BUILTIN_LABELS[tool])
    return PermissionRuleSpec("mcp", f"{server}:{tool}", "", f"{server}/{tool}")


def _valid_mcp_segment(value: Any, *, allow_colon: bool) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    if not allow_colon and ":" in cleaned:
        return None
    return cleaned


def _has_command_or_locations(tool_call: dict[str, Any]) -> bool:
    raw_input = tool_call.get("rawInput")
    if isinstance(raw_input, dict) and any(key in raw_input for key in _COMMAND_KEYS):
        return True
    locations = tool_call.get("locations")
    return isinstance(locations, list) and len(locations) > 0


def _mcp_call_target(tool_call: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(server, tool)`` for an MCP tool call, or None when it is not one or looks like a command/file edit."""
    kind = tool_call.get("kind")
    if isinstance(kind, str) and kind in _CHANGING_FILE_KINDS:
        return None
    if _has_command_or_locations(tool_call):
        return None
    raw_name = tool_call.get("name")
    raw_name = raw_name.strip() if isinstance(raw_name, str) else ""
    if raw_name == _MCP_META_TOOL:
        raw_input = tool_call.get("rawInput")
        if not isinstance(raw_input, dict):
            return None
        server = _valid_mcp_segment(raw_input.get("ServerName"), allow_colon=False)
        tool = _valid_mcp_segment(raw_input.get("ToolName"), allow_colon=True)
        if server is None or tool is None or len(f"{server}:{tool}") > _MAX_NAME:
            return None
        return (server, tool)
    builtin = _BUILTIN_TOOLS.get(raw_name)
    if builtin is not None:
        return ("towaflow", builtin)
    if raw_name.startswith("mcp__"):
        rest = raw_name[len("mcp__") :]
        raw_server, sep, raw_tool = rest.partition("__")
        if not sep:
            return None
        server = _valid_mcp_segment(raw_server, allow_colon=False)
        tool = _valid_mcp_segment(raw_tool, allow_colon=True)
        if server is None or tool is None or len(f"{server}:{tool}") > _MAX_NAME:
            return None
        return (server, tool)
    return None


def _command(tool_call: dict) -> str | None:
    raw_input = tool_call.get("rawInput")
    text = None
    if isinstance(raw_input, dict):
        for key in _COMMAND_KEYS:
            if isinstance(raw_input.get(key), str):
                text = raw_input[key]
                break
    if text is None:
        return None
    text = text.strip()
    if not text or "\0" in text or len(text) > _MAX_COMMAND:
        return None
    return text


def _paths(
    tool_call: dict,
    cwd: PurePath | str | None,
    *,
    changing: bool,
    container_mode: bool = False,
) -> list[str] | None:
    """The sorted, de-duplicated paths of the call, or None. Inside ``cwd`` a path is relative (POSIX); outside, it is
    the resolved path. A change outside ``cwd`` or in a place whose change would run code later has none.

    When ``container_mode`` is True (Docker mode), ``cwd`` is the container's POSIX working directory and paths are
    normalized purely with POSIX semantics without accessing the host filesystem."""
    locations = tool_call.get("locations")
    if cwd is None or not isinstance(locations, list) or not 0 < len(locations) <= _MAX_PATHS:
        return None
    if container_mode:
        return _container_paths(locations, cwd, changing=changing)
    try:
        root = Path(cwd).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    found: set[str] = set()
    for location in locations:
        raw = location.get("path") if isinstance(location, dict) else None
        if not isinstance(raw, str) or not raw or "\0" in raw:
            return None
        try:
            target = (root / raw).resolve()  # an absolute path replaces the root; links are followed
            lexical = Path(raw)
            lexical = lexical.relative_to(root) if lexical.is_absolute() and lexical.is_relative_to(root) else lexical
            relative = target.relative_to(root) if target.is_relative_to(root) else None
        except (OSError, RuntimeError, ValueError):
            return None
        if changing:
            if relative is None:
                return None
            if any(part.lower() in _PROTECTED for part in (*relative.parts, *lexical.parts)):
                return None
        found.add(relative.as_posix() if relative is not None else str(target))
    return sorted(found)


def _container_paths(
    locations: list[Any],
    cwd: PurePath | str,
    *,
    changing: bool,
) -> list[str] | None:
    """Normalize container-side POSIX paths against ``cwd`` without touching the host filesystem."""
    raw_root = str(cwd)
    if not raw_root or "\0" in raw_root:
        return None
    virtual_root = posixpath.normpath(raw_root.replace("\\", "/"))
    if not virtual_root.startswith("/"):
        return None
    prefix = "/" if virtual_root == "/" else virtual_root.rstrip("/") + "/"
    found: set[str] = set()
    for location in locations:
        raw = location.get("path") if isinstance(location, dict) else None
        if not isinstance(raw, str) or not raw or "\0" in raw:
            return None
        raw_posix = raw.replace("\\", "/")
        norm = posixpath.normpath(raw_posix if raw_posix.startswith("/") else posixpath.join(virtual_root, raw_posix))
        inside_virtual = norm == virtual_root or norm.startswith(prefix)
        if inside_virtual:
            rel_posix = "." if norm == virtual_root else norm[len(prefix) :]
            if changing:
                lexical = PurePosixPath(raw_posix)
                if lexical.is_absolute():
                    with contextlib.suppress(ValueError):
                        lexical = lexical.relative_to(PurePosixPath(virtual_root))
                if any(part.lower() in _PROTECTED for part in (*PurePosixPath(rel_posix).parts, *lexical.parts)):
                    return None
            found.add(rel_posix)
        else:
            if changing:
                return None
            found.add(norm)
    return sorted(found)
