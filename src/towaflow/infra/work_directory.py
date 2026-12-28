"""Checks on a workspace's work directory, and the lock that lets one run work in it at a time.

An Agent runs as a process of the person's own user, with the folder as its working directory and with write access
to it. Nothing here confines it: what to keep or undo is the person's decision (with git, ``git diff`` and
``git status`` show it). ``check_work_directory`` refuses a folder whose ``.git`` is a file (a linked work tree or a
submodule), because its git directory lies elsewhere.
"""

from __future__ import annotations

from .safe_io import open_nofollow

import hashlib
import os
from pathlib import Path

from .platform import try_lock_fd, unlock_fd
import contextlib


class WorkDirectoryError(Exception):
    """The folder cannot be used for a run."""


def require_work_directory(folder: Path) -> None:
    """Require a configured work directory to exist and be a directory."""
    if not folder.exists():
        raise WorkDirectoryError(f"the workspace's work directory {folder} does not exist")
    if not folder.is_dir():
        raise WorkDirectoryError(f"the workspace's work directory {folder} is not a directory")


def check_work_directory(folder: Path) -> None:
    require_work_directory(folder)
    git = folder / ".git"
    if git.is_file():
        raise WorkDirectoryError(
            f"{git} is a file (a linked work tree or a submodule): its git directory lies elsewhere, where TowaFlow "
            "cannot keep an agent away from it. Use the main checkout as the workspace's work directory"
        )


class WorkDirectoryLock:
    """One run at a time in a folder, across processes (the daemon and the command line)."""

    def __init__(self, state_dir: Path, folder: Path) -> None:
        digest = hashlib.sha256(str(folder.resolve()).encode("utf-8")).hexdigest()[:16]
        self.path = Path(state_dir) / "locks" / f"{digest}.lock"
        self.folder = folder
        self._fd: int | None = None

    def __enter__(self) -> WorkDirectoryLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = open_nofollow(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try_lock_fd(fd)
        except OSError as exc:
            os.close(fd)
            raise WorkDirectoryError(f"another task is already running in {self.folder}") from exc
        self._fd = fd
        return self

    def __exit__(self, *exc_info) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                unlock_fd(self._fd)
            os.close(self._fd)  # closing releases the lock
            self._fd = None
