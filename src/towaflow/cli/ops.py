"""Task, Queue, Workspace and log commands: Web API clients (docs/design/web-api.md)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .api import connect, print_json, require_workspace
from .common import CliError, UsageError, default_home


def _primary_queue(api, workspace: str) -> dict:
    queues = api.request("GET", api.workspace_path(workspace, "queues"))["items"]
    if not queues:
        raise CliError("workspace has no queue")
    if len(queues) > 1:
        raise CliError("workspace has multiple queues; the CLI works with a Workspace that has exactly one")
    return queues[0]


def _number(text: str, what: str, label: str) -> int:
    """A Task or Job number, written `5` or with its label (`TASK#5` for a Task, `JOB#5` for a Job)."""
    value = text.upper()
    if value.startswith(("TASK#", "JOB#")) and not value.startswith(label + "#"):
        raise UsageError(f"{what} must be written 5 or {label}#5: {text}")
    value = value.removeprefix(label + "#")
    try:
        number = int(value)
    except ValueError:
        raise UsageError(f"{what} must be a number: {text}") from None
    if number < 1:
        raise UsageError(f"{what} must be a positive number: {text}")
    return number


def cmd_workspace_list(args: argparse.Namespace) -> int:
    workspaces = connect().request("GET", "/workspaces", query={"page_size": 500})["items"]
    if getattr(args, "json", False):
        print_json(workspaces)
    elif not workspaces:
        print("no workspaces")
    else:
        width = max(16, len("NAME"), *(len(p["name"]) for p in workspaces))
        print(f"{'NAME':<{width}}  DISPLAY NAME")
        print(f"{'-' * width}  {'-' * 16}")
        for workspace in workspaces:
            print(f"{workspace['name']:<{width}}  {workspace['display_name']}")
    return 0


def cmd_task_import(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    if args.file == "-":
        content, fallback = sys.stdin.read(), "Imported task"
    else:
        path = Path(args.file)
        try:
            content, fallback = path.read_text(encoding="utf-8"), path.stem
        except OSError as exc:
            raise CliError(f"cannot read {args.file}: {exc.strerror or exc}") from exc
    first = next((line.lstrip("#-*> ").strip(" *_") for line in content.splitlines() if line.strip()), "")
    title = args.title or first[:80] or fallback
    api = connect()
    task = api.request(
        "POST",
        api.workspace_path(workspace, "tasks"),
        {"title": title, "content": content},
    )
    print(f"TASK#{task['number']} created: {task['title']}")
    return 0


def cmd_task_list(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    tasks = api.request(
        "GET", api.workspace_path(workspace, "tasks"), query={"status": args.status, "page": 1, "page_size": 500}
    )["items"]
    if getattr(args, "json", False):
        print_json(tasks)
    elif not tasks:
        print("no tasks")
    else:
        for task in tasks:
            print(f"TASK#{task['number']}  {task['status']:<11}  {task['title']}")
    return 0


def cmd_task_show(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    task = api.request("GET", api.workspace_path(workspace, "tasks", _number(args.id, "task number", "TASK")))
    if getattr(args, "json", False):
        print_json(task)
        return 0
    print(f"TASK#{task['number']}: {task['title']}\nstatus: {task['status']}\nworkspace: {task['workspace_name']}")
    job = task.get("latest_job")
    if job:
        line = f"latest job: JOB#{job['number']} {job['state']}"
        if job.get("queue_name"):
            line += f" in {job['queue_name']}" + (
                f" (position {job['queue_position'] + 1})" if job.get("queue_position") is not None else ""
            )
        print(line)
    print(f"\n{task['content']}")
    return 0


def cmd_queue_add(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    queue = _primary_queue(api, workspace)
    job = api.request(
        "POST",
        api.workspace_path(workspace, "jobs"),
        {"task_number": _number(args.id, "task number", "TASK"), "queue_number": queue["number"]},
    )
    print(f"JOB#{job['number']} queued from TASK#{job['task_number']}")
    return 0


def cmd_queue_remove(args: argparse.Namespace) -> int:
    """Delete a Job that waits in the Queue. A running or finished Job is refused here: deleting those is a Web UI
    (or Web API) operation, not a Queue one."""
    workspace = require_workspace(args)
    api = connect()
    path = api.workspace_path(workspace, "jobs", _number(args.id, "job number", "JOB"))
    job = api.request("GET", path)
    if job["queue_number"] is None or job["state"] not in ("queued", "on_hold"):
        raise CliError(
            f"JOB#{job['number']} is not waiting in the queue ({job['state']}); only queued Jobs are removed"
        )
    api.request("DELETE", path)
    print(f"JOB#{job['number']} deleted")
    return 0


def _queue_jobs(api, workspace: str, queue: dict) -> list[dict]:
    jobs = api.request("GET", api.workspace_path(workspace, "queues", queue["number"], "jobs"))["items"]
    return sorted(jobs, key=lambda j: (j.get("queue_position") is None, j.get("queue_position") or 0))


def cmd_queue_list(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    jobs = _queue_jobs(api, workspace, _primary_queue(api, workspace))
    if getattr(args, "json", False):
        print_json(jobs)
    elif not jobs:
        print("queue is empty")
    else:
        for job in jobs:
            position = "-" if job.get("queue_position") is None else job["queue_position"] + 1
            print(f"JOB#{job['number']}  TASK#{job['task_number']}  {job['state']:<10}  position={position}")
    return 0


def cmd_queue_start(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    queue = _primary_queue(api, workspace)
    api.request("POST", api.workspace_path(workspace, "queues", queue["number"], "start"))
    queue = api.request("GET", api.workspace_path(workspace, "queues", queue["number"]))
    print(f"queue {queue['name']} is {queue['state']}")
    return 0


def cmd_queue_cancel(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    queue = _primary_queue(api, workspace)
    api.request("POST", api.workspace_path(workspace, "queues", queue["number"], "cancel"))
    queue = api.request("GET", api.workspace_path(workspace, "queues", queue["number"]))
    print(f"queue {queue['name']} is {queue['state']}")
    return 0


def cmd_queue_status(args: argparse.Namespace) -> int:
    workspace = require_workspace(args)
    api = connect()
    queue = _primary_queue(api, workspace)
    jobs = _queue_jobs(api, workspace, queue)
    running = next(
        (j["number"] for j in jobs if j["state"] in ("running", "verifying", "user_input_required")),
        None,
    )
    waiting = sum(1 for j in jobs if j["state"] in ("queued", "on_hold"))
    if getattr(args, "json", False):
        print_json(
            {
                "workspace_name": workspace,
                "queue_number": queue["number"],
                "queue_name": queue["name"],
                "state": queue["state"],
                "running_job_number": running,
                "waiting_count": waiting,
            }
        )
    else:
        print(f"queue {queue['name']}: {queue['state']}; waiting={waiting}; running={running or '-'}")
    return 0


def _read_tail_lines(path, count: int) -> list[bytes]:
    """Read the last ``count`` lines from ``path`` in 64 KiB reverse chunks without loading the whole file."""
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        if size == 0:
            return []
        chunk_size = 65536
        pos = size
        buf = bytearray()
        newlines = 0
        while pos > 0 and newlines <= count:
            read_len = min(chunk_size, pos)
            pos -= read_len
            stream.seek(pos)
            chunk = stream.read(read_len)
            buf[:0] = chunk
            newlines += chunk.count(b"\n")
        return bytes(buf).splitlines(keepends=True)[-count:]


def cmd_logs(args: argparse.Namespace) -> int:
    """Print the latest lines of the Daemon process log; the Daemon does not have to be running."""
    lines_count = getattr(args, "lines", 100)
    if lines_count < 1:
        raise UsageError("--lines must be at least 1")
    path = default_home().expanduser() / "daemon.log"
    try:
        lines = _read_tail_lines(path, lines_count)
    except OSError as exc:
        raise CliError(f"cannot read the daemon log {path}: {exc.strerror or exc}") from exc
    for raw in lines:
        sys.stdout.write(raw.decode("utf-8", "replace"))
    sys.stdout.flush()
    return 0
