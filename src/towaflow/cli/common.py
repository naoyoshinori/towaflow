"""Helpers shared by all command modules: workspace construction, errors, JSON output."""

from __future__ import annotations

from pathlib import Path

from ..config.runtime import resolve_home


def default_home() -> Path:
    """State directory: $TOWAFLOW_HOME, else ~/.towaflow."""
    return resolve_home()


class CliError(Exception):
    """A user-facing error: printed as ``error: ...`` with exit status 1."""


class UsageError(CliError):
    """The command was used wrongly (a missing option): printed as ``error: ...`` with exit status 2."""
