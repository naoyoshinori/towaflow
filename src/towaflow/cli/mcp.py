"""`towaflow mcp`: the MCP server an Agent starts (delegates to ``towaflow_runtime.mcp_server``)."""

from __future__ import annotations

import argparse

from towaflow_runtime.mcp_server import BridgeError, serve

from .common import CliError


def cmd_mcp(args: argparse.Namespace) -> int:
    _ = args
    try:
        serve()
    except BridgeError as exc:
        raise CliError(str(exc)) from exc
    return 0
