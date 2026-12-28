"""Public facade re-exporting CLI drivers and ``CliCase`` environment."""

from __future__ import annotations

from tests.support.drivers.cli import CLI_TIMEOUT, SOURCE, CliResult, run_cli
from tests.support.env.cli import CliCase
from tests.support.env.process_groups import (
    TAG,
    register_process,
    register_tag,
    tagged_processes,
    terminate_group,
    terminate_tagged,
    unregister_process,
    unregister_tag,
)

__all__ = [
    "CLI_TIMEOUT",
    "CliCase",
    "CliResult",
    "SOURCE",
    "TAG",
    "register_process",
    "register_tag",
    "run_cli",
    "tagged_processes",
    "terminate_group",
    "terminate_tagged",
    "unregister_process",
    "unregister_tag",
]
