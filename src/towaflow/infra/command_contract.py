"""Approved v1 command argument construction without shell interpretation."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from .text_limits import MAX_COMMAND_PROMPT_BYTES, MAX_COMMAND_PROMPT_CHARS


class CommandContractError(ValueError):
    """The configured command cannot be invoked safely."""


_TEMPLATE = re.compile(r"{{\s*([a-z_][a-z0-9_]*)\s*}}")
_BRACES = re.compile(r"{{|}}")
_SPACE = " \t\r\n"


def quote_argument(argument: str) -> str:
    """One argument written so that `split_options` reads it back as the same argument."""
    if argument and not any(char in argument for char in " \t\r\n'\"\\{}"):
        return argument
    if "'" not in argument and not any(char in argument for char in "\r\n"):
        return f"'{argument}'"
    return '"' + argument.replace("\\", "\\\\").replace('"', '\\"') + '"'


def split_options(text: str) -> tuple[str, ...]:
    """Split the options a person typed into arguments. This is the only place that does it, at save time and at run
    time, and it never involves a shell.

    Spaces, tabs and line breaks separate arguments, so one line or several mean the same. A quoted part stays in one
    argument: '...' is taken literally, and "..." allows \\" and \\\\ (any other backslash is an ordinary character, as
    is every backslash outside quotes, so a Windows path survives). Adjacent parts join (--name="a b"), and "" is an
    empty argument. A line break inside quotes and a quote that is not closed are errors. `$`, `*`, `|`, `>`, `;` and
    the like are ordinary characters. A variable (`{{ prompt }}`) is one piece even though it contains spaces; it is
    replaced after the split, so its value never becomes more than the one argument it is in."""
    if not isinstance(text, str):
        raise CommandContractError("options must be text")
    arguments: list[str] = []
    current: list[str] = []
    started = False  # a token exists even when it is empty ("")
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char in _SPACE:
            if started:
                arguments.append("".join(current))
                current, started = [], False
            i += 1
        elif char in "'\"":
            started = True
            i += 1
            while True:
                if i >= size:
                    raise CommandContractError("a quote in the options is not closed")
                c = text[i]
                if c in "\r\n":
                    raise CommandContractError("a quoted argument cannot contain a line break")
                if c == char:
                    i += 1
                    break
                if char == '"' and c == "\\" and i + 1 < size and text[i + 1] in '"\\':
                    current.append(text[i + 1])
                    i += 2
                    continue
                current.append(c)
                i += 1
        else:
            started = True
            variable = _TEMPLATE.match(text, i) if char == "{" else None
            if variable:
                current.append(variable.group(0))
                i = variable.end()
            else:
                current.append(char)
                i += 1
    if started:
        arguments.append("".join(current))
    return tuple(arguments)


def render_options(
    options: Sequence[str],
    values: Mapping[str, str],
    *,
    allowed: frozenset[str],
) -> tuple[str, ...]:
    """Render approved variables in each option while preserving argv boundaries."""
    rendered: list[str] = []
    for option in options:
        if not isinstance(option, str):
            raise CommandContractError("command options must contain only strings")
        parts: list[str] = []
        cursor = 0
        for match in _TEMPLATE.finditer(option):
            literal = option[cursor : match.start()]
            if _BRACES.search(literal):
                raise CommandContractError("malformed command template")
            parts.append(literal)
            name = match.group(1)
            if name not in allowed:
                raise CommandContractError(f"unknown command variable: {name}")
            if name not in values:
                raise CommandContractError(f"missing command variable: {name}")
            parts.append(values[name])
            cursor = match.end()
        tail = option[cursor:]
        if _BRACES.search(tail):
            raise CommandContractError("malformed command template")
        parts.append(tail)
        rendered.append("".join(parts))
    return tuple(rendered)


MAX_ARGUMENT_BYTES = MAX_COMMAND_PROMPT_BYTES  # aligned with Command Agent prompt limit (64 KiB)
MAX_ARGUMENT_CHARS = MAX_COMMAND_PROMPT_CHARS  # 16,000 characters (safe on Windows CreateProcessW too)


_AGENT_VARIABLES = frozenset({"prompt", "session_id", "work_directory"})


# Example values for the preview of a command line in the settings.
_EXAMPLES = {
    "prompt": "Example prompt",
    "session_id": "0f8e1c52-3b7a-4d1e-9a6b-2c4d5e6f7a8b",
    "work_directory": "/path/to/work",
}
#: The variables each kind of command may use.
PREVIEW_KINDS = {
    "command": _AGENT_VARIABLES,
    "acp": frozenset(),
    "workflow": frozenset({"work_directory"}),
}


def build_command_argv(
    command: str,
    options: str,
    *,
    kind: str,
    values: Mapping[str, str],
) -> tuple[str, ...]:
    """Build and validate a shell-free argument vector for `kind`, enforcing the per-argument byte limit."""
    allowed = PREVIEW_KINDS.get(kind)
    if allowed is None:
        raise CommandContractError(f"unknown command kind: {kind}")
    argv = _argv(command, render_options(split_options(options), values, allowed=allowed))
    for argument in argv:
        if len(argument.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            raise CommandContractError(
                f"a command argument is too large (the limit is {MAX_ARGUMENT_BYTES} bytes (64 KiB) "
                f"and {MAX_ARGUMENT_CHARS} characters)"
            )
        if len(argument) > MAX_ARGUMENT_CHARS:
            raise CommandContractError(
                f"a command argument is too large ({len(argument)} characters; "
                f"the limit is {MAX_ARGUMENT_CHARS} characters and {MAX_ARGUMENT_BYTES} bytes (64 KiB))"
            )
    return argv


def agent_argv(
    command: str,
    options: str,
    *,
    prompt: str,
    session_id: str,
    work_directory: str,
) -> tuple[str, ...]:
    """Agent options may use {{ prompt }}, {{ session_id }} and {{ work_directory }}. An argument too large for the
    operating system or over the limit is an error: nothing is truncated."""
    values = {"prompt": prompt, "session_id": session_id, "work_directory": work_directory}
    return build_command_argv(command, options, kind="command", values=values)


def check_agent_options(field: str, options: str) -> None:
    """Raise CommandContractError when an Agent's options cannot be split or rendered (an unclosed quote, an unknown
    variable, bad braces)."""
    try:
        agent_argv("x", options, prompt="p", session_id="s", work_directory="/w")
    except CommandContractError as exc:
        raise CommandContractError(f"{field}: {exc}") from exc


def workflow_argv(command: str, options: str, *, work_directory: str) -> tuple[str, ...]:
    """Workflow options may use {{ work_directory }}."""
    return build_command_argv(command, options, kind="workflow", values={"work_directory": work_directory})


def preview_command(command: str, options: str, kind: str) -> tuple[str, ...]:
    """The arguments a command would start with, using example values; CommandContractError says what is wrong."""
    allowed = PREVIEW_KINDS[kind]
    return build_command_argv(command, options, kind=kind, values={name: _EXAMPLES[name] for name in allowed})


def check_workflow_options(options: str) -> None:
    try:
        workflow_argv("x", options, work_directory="/w")
    except CommandContractError as exc:
        raise CommandContractError(f"options: {exc}") from exc


def _argv(command: str, options: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(command, str) or not command.strip():
        raise CommandContractError("command must not be empty")
    if _BRACES.search(command):
        raise CommandContractError("command does not support templates")
    if "\x00" in command or any("\x00" in option for option in options):
        raise CommandContractError("command arguments must not contain NUL")
    return (command, *options)
