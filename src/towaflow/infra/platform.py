"""The operating-system primitives TowaFlow needs, behind one module: process liveness and identity, ending a process
and everything it started, the stop signal of the daemon, and the lock on a file.

POSIX is the reference (`_platform_posix.py`); Windows 10/11 (`_platform_win32.py`) uses `ctypes` and the Win32 API
only, so it adds no dependency. This module dispatches once at import time on `sys.platform == "win32"`.
"""

from __future__ import annotations

import os
import sys

IS_WINDOWS = os.name == "nt"

if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    from ._platform_win32 import (
        ProcessTree,
        StopSignal,
        group_alive,
        is_towaflow_process,
        kill_process_tree,
        pid_alive,
        process_start_token,
        terminate_pid,
        terminate_process_tree,
        try_lock_fd,
        unlock_fd,
    )
else:
    from ._platform_posix import (
        ProcessTree,
        StopSignal,
        group_alive,
        is_towaflow_process,
        kill_process_tree,
        pid_alive,
        process_start_token,
        terminate_pid,
        terminate_process_tree,
        try_lock_fd,
        unlock_fd,
    )

__all__ = [
    "IS_WINDOWS",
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
