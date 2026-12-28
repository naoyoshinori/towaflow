"""Records the process groups the daemon starts, so the next daemon can end what a killed daemon left behind.

Every Agent and Workflow runs in a session of its own (a Job Object on Windows), so killing the
daemon does not end them on POSIX. A row is written right after a process starts and removed when it has ended. At
start-up the rows that are still there belong to processes nobody is watching: `terminate_orphans` ends them, but
only when the process is the one that was recorded (docs/design/security.md).
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from sqlalchemy import delete, select

from ..infra import platform
from ..infra.clock import now_utc
from ..database import Database
from ..database.tables import RunningProcessRow

log = logging.getLogger("towaflow.processes")

PURPOSES = ("agent", "workflow", "acp", "workspace", "process")
DEFAULT_COMPOSE_DOWN_TIMEOUT_SEC = 5


def down_compose_project(
    project_name: str,
    *,
    docker_executable: str = "docker",
    timeout_sec: int = DEFAULT_COMPOSE_DOWN_TIMEOUT_SEC,
    compose_files: tuple[Path, ...] = (),
    env: Mapping[str, str] | None = None,
) -> bool:
    """Tear down a Docker Compose project without ever passing ``-v`` / ``--volumes``."""
    argv = [docker_executable, "compose", "-p", project_name]
    for path in compose_files:
        argv.extend(["-f", str(path)])
    argv.extend(["down", "--timeout", str(max(1, int(timeout_sec))), "--remove-orphans"])
    try:
        proc = subprocess.run(  # noqa: S603
            argv,
            env=dict(env) if env is not None else None,
            capture_output=True,
            text=True,
            timeout=max(10.0, float(timeout_sec) + 15.0),
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start_token(pid: int) -> str | None:
    """A string that identifies the process `pid` for as long as it lives, or None when it cannot be told (see
    `platform.process_start_token`). A reused pid has another start time, so a changed token means the recorded
    process is gone."""
    return platform.process_start_token(pid)


def _group_alive(pgid: int) -> bool:
    """Whether the process group has a member that is still running."""
    return platform.group_alive(pgid)


class ProcessRegistry:
    def __init__(self, database: Database):
        self.database = database

    def register(self, pid: int, purpose: str) -> int | None:
        """Record the process group led by `pid` (a process started in a new session). Returns the row id, or None
        when the process cannot be identified; a process that cannot be identified is not recorded, because it could
        not be ended safely later. Never raises: a Database problem must not stop the work being run."""
        token = start_token(pid)
        if token is None:
            return None
        try:
            with self.database.transaction() as session:
                row = RunningProcessRow(
                    pid=pid,
                    pgid=pid,
                    start_token=token,
                    runtime_kind="host",
                    compose_project=None,
                    purpose=purpose,
                    created_at=now_utc(),
                )
                session.add(row)
                session.flush()
                return row.id
        except Exception:
            log.warning("could not record process %s (%s)", pid, purpose, exc_info=True)
            return None

    def register_compose(self, project_name: str, purpose: str = "acp") -> int | None:
        """Record a Docker Compose project before startup so crash recovery can tear it down safely."""
        cleaned = project_name.strip()
        if not cleaned:
            return None
        try:
            with self.database.transaction() as session:
                row = RunningProcessRow(
                    pid=None,
                    pgid=None,
                    start_token=None,
                    runtime_kind="docker_compose",
                    compose_project=cleaned,
                    purpose=purpose,
                    created_at=now_utc(),
                )
                session.add(row)
                session.flush()
                return row.id
        except Exception:
            log.warning("could not record compose project %s (%s)", cleaned, purpose, exc_info=True)
            return None

    def release(self, row_id: int | None) -> None:
        if row_id is None:
            return
        try:
            with self.database.transaction() as session:
                session.execute(delete(RunningProcessRow).where(RunningProcessRow.id == row_id))
        except Exception:
            log.warning("could not remove process record %s", row_id, exc_info=True)

    def terminate_orphans(
        self,
        grace_sec: float = 2.0,
        *,
        docker_executable: str = "docker",
        compose_down: Callable[[str], bool] | None = None,
    ) -> list[dict]:
        """End the host process groups and Docker Compose projects recorded by a daemon that did not finish, then
        forget them. Host groups receive SIGTERM first, then SIGKILL after ``grace_sec`` (verified via start token).
        Docker Compose projects are torn down via ``docker compose -p <project> down --timeout 5 --remove-orphans``
        (never ``-v``). Returns what was done, one dict per row."""
        with self.database.read() as session:
            rows = list(session.scalars(select(RunningProcessRow).order_by(RunningProcessRow.id)))
            records = [(r.id, r.pid, r.pgid, r.start_token, r.runtime_kind, r.compose_project, r.purpose) for r in rows]
        report: list[dict] = []
        targets: list[tuple[dict, int]] = []
        down_fn = compose_down or (lambda proj: down_compose_project(proj, docker_executable=docker_executable))
        for _row_id, pid, pgid, token, runtime_kind, compose_project, purpose in records:
            if runtime_kind == "docker_compose":
                item: dict = {
                    "runtime_kind": "docker_compose",
                    "compose_project": compose_project,
                    "purpose": purpose,
                    "action": "none",
                }
                report.append(item)
                if compose_project:
                    ok = down_fn(compose_project)
                    item["action"] = "compose_down" if ok else "compose_down_failed"
                continue
            item = {"pid": pid, "purpose": purpose, "action": "none"}
            report.append(item)
            if pid is None or pgid is None or token is None:
                item["action"] = "unverified"
                continue
            current = start_token(pid)
            if current is not None and current != token:
                item["action"] = "reused"  # the pid belongs to another process now
            elif current is None and not _group_alive(pgid):
                item["action"] = "gone"
            else:  # the recorded process, or its group whose leader has ended
                if platform.IS_WINDOWS:
                    # Only a verified process is ended (the token matched, or its pid is gone); with what it started,
                    # which a Job Object that was not applied would not have ended.
                    item["action"] = (
                        "killed" if current is not None and platform.terminate_process_tree(pid) else "unverified"
                    )
                    continue
                try:
                    os.killpg(pgid, signal.SIGTERM)
                    item["action"] = "terminated"
                    targets.append((item, pgid))
                except ProcessLookupError:
                    item["action"] = "gone"
                except PermissionError:
                    item["action"] = "unverified"
        deadline = time.monotonic() + grace_sec
        while targets and time.monotonic() < deadline:
            if not any(_group_alive(pgid) for _, pgid in targets):
                break
            time.sleep(0.05)
        for item, pgid in targets:
            if _group_alive(pgid):
                try:
                    os.killpg(pgid, signal.SIGKILL)
                    item["action"] = "killed"
                except (ProcessLookupError, PermissionError):
                    pass
        ids = [r[0] for r in records]
        if ids:
            with self.database.transaction() as session:
                session.execute(delete(RunningProcessRow).where(RunningProcessRow.id.in_(ids)))
        for item in report:
            if item["action"] == "compose_down":
                log.warning(
                    "torn down an orphaned %s Docker Compose project left by an earlier daemon: %s",
                    item["purpose"],
                    item["compose_project"],
                )
            elif item["action"] == "compose_down_failed":
                log.warning(
                    "failed to tear down orphaned %s Docker Compose project %s",
                    item["purpose"],
                    item["compose_project"],
                )
            elif item["action"] in ("terminated", "killed"):
                log.warning(
                    "ended an orphaned %s process left by an earlier daemon: pid %s", item["purpose"], item["pid"]
                )
            elif item["action"] in ("unverified", "reused"):
                log.warning(
                    "left process %s (%s) alone: it is not the one the daemon started", item["pid"], item["purpose"]
                )
        return report
