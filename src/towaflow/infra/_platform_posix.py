"""POSIX implementation of TowaFlow's operating-system primitives."""

from __future__ import annotations

import fcntl
import os
import shlex
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from towaflow_runtime.process import process_start_token

from .safe_io import parse_ascii_uint

__all__ = [
    "ProcessTree",
    "StopSignal",
    "group_alive",
    "is_towaflow_process",
    "kill_process_tree",
    "pid_alive",
    "process_start_token",
    "terminate_pid",
    "terminate_process_tree",
    "try_lock_fd",
    "unlock_fd",
]


# ---- process liveness and identity ------------------------------------------------------------------------------


def pid_alive(pid: int) -> bool:
    """Whether a process with this pid is running. A zombie (ended, not yet collected) is not running."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", "rb") as stream:
            data = stream.read()
    except OSError:
        return True
    end = data.rfind(b")")
    return not (end != -1 and data[end + 2 : end + 3] == b"Z")


def group_alive(pgid: int) -> bool:
    """Whether the process group has a member that is still running. A zombie (ended, not yet collected by its
    parent) is not one: it cannot be ended again, and waiting for it would only use up a grace period."""
    if sys.platform.startswith("linux"):
        for entry in Path("/proc").iterdir():
            if parse_ascii_uint(entry.name) is None:
                continue
            try:
                text = (entry / "stat").read_text()
                state, _ppid, group = text[text.rindex(")") + 2 :].split()[:3]
            except (OSError, ValueError):
                continue
            if group == str(pgid) and state != "Z":
                return True
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _argv_is_towaflow(argv: Sequence[str]) -> bool:
    if not argv:
        return False
    if "towaflow" in Path(argv[0]).name.lower():
        return True
    return any("towaflow" in arg.lower() for arg in argv[1:])


def is_towaflow_process(pid: int) -> bool:
    """Whether `pid` is a TowaFlow process, so a stale file with a reused pid never makes us stop a stranger."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        try:
            text = subprocess.run(  # noqa: S603  # fixed POSIX ps command with integer pid
                ["ps", "-p", str(pid), "-o", "command="],  # noqa: S607  # fixed POSIX ps command
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        try:
            argv = shlex.split(text)
        except ValueError:
            argv = text.split()
    else:
        argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    return _argv_is_towaflow(argv)


def terminate_pid(pid: int) -> bool:
    """Windows-only helper; POSIX ends process groups with `os.killpg`."""
    raise NotImplementedError("terminate_pid is for Windows")  # pragma: no cover


def kill_process_tree(pid: int) -> bool:
    """Windows-only helper; POSIX ends process groups with `os.killpg`."""
    raise NotImplementedError("kill_process_tree is for Windows")  # pragma: no cover


def terminate_process_tree(pid: int) -> bool:
    """Windows-only helper; POSIX ends process groups with `os.killpg`."""
    raise NotImplementedError("terminate_process_tree is for Windows")  # pragma: no cover


# ---- a process and everything it starts -------------------------------------------------------------------------


class ProcessTree:
    """One child process and all it starts, ended together via a dedicated POSIX session and process group."""

    def __init__(self, process: subprocess.Popen) -> None:
        self.process = process

    @staticmethod
    def popen_options() -> dict:
        return {"start_new_session": True}

    def terminate(self) -> bool:
        """Ask the tree to end (SIGTERM). Returns False when there is nothing left to signal."""
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return False
        return True

    def kill(self) -> bool:
        """End the whole tree now (SIGKILL). Returns False when there was nothing left to end."""
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return False
        return True

    def close(self) -> None:
        return None


# ---- the stop signal of the daemon (Windows-only stub on POSIX) ------------------------------------------------


class StopSignal:
    """Windows-only named event stub; POSIX uses SIGTERM."""

    def __init__(self, handle: object) -> None:
        self._handle = handle

    @classmethod
    def create(cls, pid: int) -> StopSignal:
        raise NotImplementedError("StopSignal is for Windows")  # pragma: no cover

    @classmethod
    def send(cls, pid: int) -> bool:
        raise NotImplementedError("StopSignal is for Windows")  # pragma: no cover

    def wait(self, timeout_sec: float) -> bool:
        del timeout_sec
        return False  # pragma: no cover

    def close(self) -> None:
        self._handle = None  # pragma: no cover


# ---- file locks ------------------------------------------------------------------------------------------------


def try_lock_fd(fd: int) -> None:
    """Take an exclusive lock on the file without waiting. Raises OSError when another holder has it."""
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_fd(fd: int) -> None:
    """Release the lock of `try_lock_fd`. Closing the descriptor also does."""
    fcntl.flock(fd, fcntl.LOCK_UN)
