"""Shared process-group registry and deterministic cleanup for test harness subprocesses.

Specification: docs/design/testing.md.

Harness helpers (``Daemon``, ``CliCase``, ``run_cli``) start child processes in isolated process groups
(``start_new_session=True``) and register them here. Normal fixture / ``addCleanup`` teardowns remain the
primary cleanup path; ``reap_all()`` is invoked by ``tests/conftest.py::pytest_sessionfinish`` (in each
pytest / pytest-xdist worker process) and ``atexit`` as a safety net if a test is aborted mid-body.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TAG = "TOWAFLOW_E2E_TAG"
DEFAULT_GRACE_SEC = 5.0


def _proc_stat_info(pid: int) -> tuple[str, int] | None:
    """Return ``(state, starttime_ticks)`` from ``/proc/<pid>/stat``, or None if gone."""
    try:
        after_comm = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return after_comm[0], int(after_comm[19])
    except (FileNotFoundError, ProcessLookupError, IndexError, ValueError, OSError):
        return None


def _is_same_live_process(pid: int, starttime: int | None) -> bool:
    """Return True if ``pid`` is still alive and (when known on Linux) has the same ``starttime``."""
    if pid <= 0:
        return False
    if sys.platform.startswith("linux"):
        info = _proc_stat_info(pid)
        if info is None:
            return False
        state, current_start = info
        if state in {"Z", "X"}:
            return False
        return starttime is None or current_start == starttime
    return alive(pid)


def alive(pid: int) -> bool:
    """Return True if ``pid`` is alive (excluding zombies and dead tasks)."""
    if pid <= 0:
        return False
    if sys.platform.startswith("linux"):
        info = _proc_stat_info(pid)
        return info is not None and info[0] not in {"Z", "X"}
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def tagged_processes(tag: str) -> list[int]:
    """Return live PIDs (excluding the current process) whose environment carries ``TAG=<tag>``."""
    if not tag or not sys.platform.startswith("linux"):
        return []
    needle = f"{TAG}={tag}".encode() + b"\0"
    self_pid = os.getpid()
    found: list[int] = []
    proc_root = Path("/proc")
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == self_pid:
            continue
        try:
            if needle in (entry / "environ").read_bytes() and alive(pid):
                found.append(pid)
        except OSError:
            continue  # exited meanwhile or owned by another user
    return found


def _pgid_of(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        return None


def _signal_pgid(pgid: int, sig: int) -> None:
    if pgid <= 0 or pgid == os.getpgrp():
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pgid, sig)


def _signal_pid(pid: int, sig: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.kill(pid, sig)


@dataclass(frozen=True)
class TrackedProcessGroup:
    """Metadata for a subprocess group owned by the test harness."""

    pgid: int
    pid: int
    tag: str | None = None
    proc: subprocess.Popen[Any] | None = None
    label: str = ""


class ProcessGroupRegistry:
    """Thread-safe, per-worker registry of harness-owned process groups and environment tags."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._groups: dict[tuple[int, int], TrackedProcessGroup] = {}
        self._tags: set[str] = set()

    def register_process(
        self,
        proc: subprocess.Popen[Any],
        *,
        tag: str | None = None,
        label: str = "",
    ) -> TrackedProcessGroup:
        """Register a ``Popen`` process (expected to be started with ``start_new_session=True``)."""
        pgid = _pgid_of(proc.pid) or proc.pid
        entry = TrackedProcessGroup(pgid=pgid, pid=proc.pid, tag=tag, proc=proc, label=label)
        with self._lock:
            self._groups[(entry.pgid, entry.pid)] = entry
        return entry

    def unregister_process(self, entry: TrackedProcessGroup) -> None:
        with self._lock:
            self._groups.pop((entry.pgid, entry.pid), None)

    def register_tag(self, tag: str) -> None:
        if tag:
            with self._lock:
                self._tags.add(tag)

    def unregister_tag(self, tag: str) -> None:
        with self._lock:
            self._tags.discard(tag)

    def snapshot(self) -> tuple[list[TrackedProcessGroup], list[str]]:
        with self._lock:
            return list(self._groups.values()), sorted(self._tags)

    def terminate_group(
        self,
        entry: TrackedProcessGroup,
        *,
        grace_sec: float = DEFAULT_GRACE_SEC,
        force: bool = False,
        reap_tag: bool = False,
    ) -> list[int]:
        """Terminate a registered process group via ``SIGTERM -> grace -> SIGKILL`` (idempotent).

        Signals ``os.killpg(entry.pgid, ...)`` only while ``entry.proc`` has not yet been reaped
        (guaranteeing the OS cannot have recycled ``entry.pgid``). When ``reap_tag=True`` and
        ``entry.tag`` is set, also reaps any tagged descendants that moved into another session.
        """
        proc = entry.proc
        if proc is not None and proc.poll() is None:
            if force:
                _signal_pgid(entry.pgid, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=max(grace_sec, 1.0))
            else:
                _signal_pgid(entry.pgid, signal.SIGTERM)
                try:
                    proc.wait(timeout=max(grace_sec, 0.0))
                except subprocess.TimeoutExpired:
                    _signal_pgid(entry.pgid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                        proc.wait(timeout=max(grace_sec, 1.0))

        still_running: list[int] = []
        if proc is None or proc.poll() is not None:
            self.unregister_process(entry)
        else:
            still_running.append(entry.pid)

        if reap_tag and entry.tag:
            still_running.extend(self.terminate_tagged(entry.tag, grace_sec=grace_sec, force=force))
        return sorted(set(still_running))

    def terminate_tagged(
        self,
        tag: str,
        *,
        grace_sec: float = DEFAULT_GRACE_SEC,
        force: bool = False,
        attempts: int = 3,
    ) -> list[int]:
        """Terminate all live processes carrying ``TAG=<tag>`` via ``SIGTERM -> grace -> SIGKILL``.

        Safe to call repeatedly and never signals the current test runner's own process group.
        """
        pids = tagged_processes(tag)
        if not pids:
            return []

        own_pgid = os.getpgrp()
        # Track (pid -> starttime) for every observed tagged process so we keep waiting
        # through Linux's do_exit() window where exit_mm() clears /proc/<pid>/environ
        # before /proc/<pid>/stat transitions from R to Z/X.
        tracked: dict[int, int | None] = {}

        def _refresh_remaining() -> list[int]:
            for pid in tagged_processes(tag):
                if pid not in tracked:
                    info = _proc_stat_info(pid) if sys.platform.startswith("linux") else None
                    tracked[pid] = info[1] if info is not None else None
            for pid in list(tracked):
                if not _is_same_live_process(pid, tracked[pid]):
                    tracked.pop(pid, None)
            return sorted(tracked)

        pids = _refresh_remaining()
        if not pids:
            return []

        if not force and grace_sec > 0:
            self._signal_verified_pids(pids, signal.SIGTERM, own_pgid)
            deadline = time.monotonic() + grace_sec
            while time.monotonic() < deadline:
                pids = _refresh_remaining()
                if not pids:
                    return []
                time.sleep(0.05)

        for _ in range(max(attempts, 1)):
            pids = _refresh_remaining()
            if not pids:
                return []
            self._signal_verified_pids(pids, signal.SIGKILL, own_pgid)
            kill_deadline = time.monotonic() + min(max(grace_sec, 0.5), 2.0)
            while time.monotonic() < kill_deadline:
                pids = _refresh_remaining()
                if not pids:
                    return []
                time.sleep(0.05)

        return _refresh_remaining()

    @staticmethod
    def _signal_verified_pids(pids: list[int], sig: int, own_pgid: int) -> None:
        signaled_pgids: set[int] = set()
        for pid in pids:
            pgid = _pgid_of(pid)
            # Only signal the whole process group when the verified tagged PID is itself
            # the leader of a separate process group (never our own pytest worker group).
            if pgid is not None and pgid == pid and pgid != own_pgid and pgid not in signaled_pgids:
                _signal_pgid(pgid, sig)
                signaled_pgids.add(pgid)
            _signal_pid(pid, sig)

    def reap_all(self, *, grace_sec: float = 2.0) -> list[int]:
        """Safety-net cleanup for all registered process groups and tags in this worker."""
        groups, tags = self.snapshot()
        stragglers: list[int] = []
        for entry in groups:
            stragglers.extend(self.terminate_group(entry, grace_sec=grace_sec, reap_tag=bool(entry.tag)))
        for tag in tags:
            remaining = self.terminate_tagged(tag, grace_sec=grace_sec)
            stragglers.extend(remaining)
            if not remaining:
                self.unregister_tag(tag)
        return sorted(set(stragglers))


_DEFAULT_REGISTRY = ProcessGroupRegistry()


def register_process(
    proc: subprocess.Popen[Any],
    *,
    tag: str | None = None,
    label: str = "",
) -> TrackedProcessGroup:
    return _DEFAULT_REGISTRY.register_process(proc, tag=tag, label=label)


def unregister_process(entry: TrackedProcessGroup) -> None:
    _DEFAULT_REGISTRY.unregister_process(entry)


def register_tag(tag: str) -> None:
    _DEFAULT_REGISTRY.register_tag(tag)


def unregister_tag(tag: str) -> None:
    _DEFAULT_REGISTRY.unregister_tag(tag)


def terminate_group(
    entry: TrackedProcessGroup,
    *,
    grace_sec: float = DEFAULT_GRACE_SEC,
    force: bool = False,
    reap_tag: bool = False,
) -> list[int]:
    return _DEFAULT_REGISTRY.terminate_group(entry, grace_sec=grace_sec, force=force, reap_tag=reap_tag)


def terminate_tagged(
    tag: str,
    *,
    grace_sec: float = DEFAULT_GRACE_SEC,
    force: bool = False,
    attempts: int = 3,
) -> list[int]:
    return _DEFAULT_REGISTRY.terminate_tagged(tag, grace_sec=grace_sec, force=force, attempts=attempts)


def reap_all(*, grace_sec: float = 2.0) -> list[int]:
    return _DEFAULT_REGISTRY.reap_all(grace_sec=grace_sec)


atexit.register(reap_all)
