"""Command line interface: local maintenance commands and a Web API client for the daemon."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from .._version import __version__
from ..config.runtime import RuntimeConfigError
from ..database import DatabaseError
from ..infra import work_directory
from ..infra.network import NetworkError
from .common import CliError, UsageError
from .daemon import (
    cmd_daemon_restart,
    cmd_daemon_start,
    cmd_daemon_status,
    cmd_daemon_stop,
)
from .maintenance import cmd_doctor, cmd_init
from .mcp import cmd_mcp
from .ops import (
    cmd_logs,
    cmd_queue_remove,
    cmd_task_import,
    cmd_task_list,
    cmd_task_show,
    cmd_queue_add,
    cmd_queue_list,
    cmd_queue_start,
    cmd_queue_cancel,
    cmd_queue_status,
    cmd_workspace_list,
)
import contextlib


def _add_init_commands(commands: argparse._SubParsersAction) -> None:
    init = commands.add_parser("init", help="create a new database and an example configuration")
    init.set_defaults(func=cmd_init)


def _add_workspace_commands(commands: argparse._SubParsersAction) -> None:
    workspaces = commands.add_parser("workspace", help="list workspaces")
    sub = workspaces.add_subparsers(dest="workspace_command", required=True, metavar="<subcommand>")
    listing = sub.add_parser("list", help="list workspace names and titles")
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit machine-readable JSON")
    listing.set_defaults(func=cmd_workspace_list)


_TASK_STATUSES: tuple[str, ...] = ("todo", "in_progress", "done")

_START_FLAGS: tuple[tuple[str, dict], ...] = (
    ("--port", {"type": int, "help": "port, 0 to 65535 (default: [daemon] port, else 8765; 0 selects a free port)"}),
    ("--host", {"help": "address to listen on (default: [daemon] host, else loopback only)"}),
)


def _add_daemon_commands(commands: argparse._SubParsersAction) -> None:
    start = commands.add_parser("start", help="start the daemon (web interface and API) in the foreground")
    for flag, kwargs in _START_FLAGS:
        start.add_argument(flag, **kwargs)
    start.add_argument(
        "-d", dest="background", action="store_true", help="detach and run in the background (log: daemon.log)"
    )
    start.add_argument("--no-console", action="store_true", help=argparse.SUPPRESS)
    start.set_defaults(func=cmd_daemon_start)
    restart = commands.add_parser(
        "restart", help="stop the daemon if it runs, then start it in the background using config.toml"
    )
    restart.set_defaults(func=cmd_daemon_restart)
    commands.add_parser("stop", help="stop the running daemon (waits for it to finish)").set_defaults(
        func=cmd_daemon_stop
    )
    commands.add_parser("status", help="is the daemon running? (exit status 3 if not)").set_defaults(
        func=cmd_daemon_status
    )


def _add_task_commands(commands: argparse._SubParsersAction) -> None:
    task = commands.add_parser("task", help="bring tasks in and look at them (needs -p WORKSPACE before the command)")
    task_commands = task.add_subparsers(dest="task_command", required=True, metavar="<subcommand>")

    import_ = task_commands.add_parser("import", help="add a plain-text file (Markdown or any text) as a To Do Task")
    import_.add_argument(
        "file", metavar="FILE", help="a plain-text file used as the Task content, or - for standard input"
    )
    import_.add_argument("--title", metavar="TITLE", help="title for the new Task")
    import_.set_defaults(func=cmd_task_import)

    listing = task_commands.add_parser("list", help="list the tasks of the workspace")
    listing.add_argument("--status", choices=_TASK_STATUSES)
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    listing.set_defaults(func=cmd_task_list)

    show = task_commands.add_parser("show", help="show a task (TASK#5 or 5) with its latest job")
    show.add_argument("id")
    show.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    show.set_defaults(func=cmd_task_show)


def _add_queue_commands(commands: argparse._SubParsersAction) -> None:
    queue = commands.add_parser("queue", help="the task queue of a workspace (needs -p WORKSPACE)")
    sub = queue.add_subparsers(dest="queue_command", required=True, metavar="<subcommand>")
    add = sub.add_parser("add", help="put a task (TASK#5 or 5) at the end of the queue")
    add.add_argument("id")
    add.set_defaults(func=cmd_queue_add)
    remove = sub.add_parser("remove", help="delete a Job (JOB#5 or 5) that is waiting in the queue")
    remove.add_argument("id")
    remove.set_defaults(func=cmd_queue_remove)
    listing = sub.add_parser("list", help="list unfinished Jobs in Queue order")
    listing.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    listing.set_defaults(func=cmd_queue_list)
    sub.add_parser("start", help="start the queue in the background (needs a daemon)").set_defaults(
        func=cmd_queue_start
    )
    sub.add_parser("cancel", help="cancel the job in progress and stop the queue (needs a daemon)").set_defaults(
        func=cmd_queue_cancel
    )
    status = sub.add_parser("status", help="show Queue state, stop reason, running Job, and waiting count")
    status.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    status.set_defaults(func=cmd_queue_status)


def _add_logs_commands(commands: argparse._SubParsersAction) -> None:
    logs = commands.add_parser(
        "logs", help="show recent lines of the daemon log (daemon.log); the daemon need not be running"
    )
    logs.add_argument(
        "-n",
        "--lines",
        type=int,
        default=100,
        metavar="N",
        help="number of recent lines to display (default: 100)",
    )
    logs.set_defaults(func=cmd_logs)


def _add_mcp_commands(commands: argparse._SubParsersAction) -> None:
    mcp_cmd = commands.add_parser(
        "mcp",
        help="MCP server (stdio) for Tasks, Knowledge, and Agent requests; started by the Agent, inside a turn",
    )
    mcp_cmd.set_defaults(func=cmd_mcp)


def _add_doctor_commands(commands: argparse._SubParsersAction) -> None:
    doctor_cmd = commands.add_parser("doctor", help="check configuration and database integrity")
    doctor_cmd.set_defaults(func=cmd_doctor)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="towaflow",
        description="A local-first context orchestration platform for human-AI collaboration.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-p",
        dest="workspace",
        metavar="WORKSPACE",
        help="the workspace that task and queue commands work in (required by them)",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON where supported")
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    _add_init_commands(commands)
    _add_mcp_commands(commands)
    _add_doctor_commands(commands)
    _add_daemon_commands(commands)
    _add_workspace_commands(commands)
    _add_task_commands(commands)
    _add_queue_commands(commands)
    _add_logs_commands(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        # The reader of our output went away (for example `towaflow task list | head`): exit quietly.
        with contextlib.suppress(OSError, ValueError):
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 141
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (
        CliError, DatabaseError, RuntimeConfigError, NetworkError,
        work_directory.WorkDirectoryError,
    ) as exc:  # fmt: skip
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
