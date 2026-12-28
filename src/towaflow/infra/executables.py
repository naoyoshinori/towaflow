"""Checks that a configured executable exists, without running it."""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path


class ExecutableError(ValueError):
    """The configured executable is missing or cannot be run."""


def locate(command: str) -> str | None:
    """The executable a command names, or None. A value with a path separator is a path; a bare name is looked up in
    the PATH of this (the Daemon's) process, which is also the PATH the command is started with."""
    if os.sep in command or (os.altsep and os.altsep in command):
        path = Path(command).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        # Windows: a path without its extension (`C:\tools\agent`) is the file PATHEXT adds one to (`.exe`, `.cmd`).
        return shutil.which(str(path)) if os.name == "nt" else None
    return shutil.which(command)


def resolve_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """The argv a process is started with. On Windows `CreateProcess` does not add `.exe` or search PATHEXT the way a
    shell does, so the program is looked up first (`argv[0]` stays as it is when it is not found, so the start error
    names what the person configured). Elsewhere the argv is unchanged."""
    if os.name == "nt" and argv:
        found = locate(argv[0])
        if found:
            return (found, *argv[1:])
    return tuple(argv)


find = locate  # the name `check` goes through; tests replace it where commands are fake


def check(command: str, owner: str) -> None:
    """Raise ExecutableError naming `owner` (for example "Agent 'codex'") when the executable is not usable."""
    if find(command) is None:
        raise ExecutableError(f"{owner}: executable not found or not executable: {command}")
