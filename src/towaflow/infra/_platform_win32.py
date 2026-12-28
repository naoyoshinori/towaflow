"""Windows (Win32 ctypes) implementation of TowaFlow's operating-system primitives.

Kept importable on non-Windows platforms so unit tests can exercise `ProcessTree.kill` and `terminate_process_tree`
with mocked Win32 handles and `subprocess.run`.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from typing import Any

_SYNCHRONIZE = 0x00100000
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_ERROR_ACCESS_DENIED = 5
_EVENT_MODIFY_STATE = 0x0002
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9

_k32: Any = None

if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    import ctypes.wintypes as wt
    import msvcrt

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.CloseHandle.restype = wt.BOOL
    _k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    _k32.WaitForSingleObject.restype = wt.DWORD
    _k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wt.BOOL
    _k32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME),
                                     ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME)]  # fmt: skip
    _k32.GetProcessTimes.restype = wt.BOOL
    _k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    _k32.TerminateProcess.restype = wt.BOOL
    _k32.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
    _k32.CreateJobObjectW.restype = wt.HANDLE
    _k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
    _k32.SetInformationJobObject.restype = wt.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    _k32.AssignProcessToJobObject.restype = wt.BOOL
    _k32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
    _k32.TerminateJobObject.restype = wt.BOOL
    _k32.CreateEventW.argtypes = [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    _k32.CreateEventW.restype = wt.HANDLE
    _k32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    _k32.OpenEventW.restype = wt.HANDLE
    _k32.SetEvent.argtypes = [wt.HANDLE]
    _k32.SetEvent.restype = wt.BOOL

    class _BasicLimit(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wt.DWORD),
            ("SchedulingClass", wt.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]  # fmt: skip

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimit),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]


def _open(pid: int, access: int) -> Any:  # pragma: no cover
    handle = _k32.OpenProcess(access, False, pid)
    return handle or None


# ---- process liveness and identity ------------------------------------------------------------------------------


def pid_alive(pid: int) -> bool:  # pragma: no cover
    """Whether a process with this pid is running."""
    if sys.platform != "win32":
        raise NotImplementedError("pid_alive in _platform_win32 is for Windows")
    handle = _open(pid, _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION)
    if handle is None:  # no such process, or one this user may not open (it exists)
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        return bool(_k32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT)
    finally:
        _k32.CloseHandle(handle)


def group_alive(pgid: int) -> bool:  # pragma: no cover
    """Whether the process group has a member that is still running."""
    return pid_alive(pgid)


def is_towaflow_process(pid: int) -> bool:  # pragma: no cover
    """Whether `pid` is a TowaFlow (or at least a Python) process, so a stale file with a reused pid never makes us
    stop a stranger."""
    if sys.platform == "win32":
        handle = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if handle is None:
            return False
        try:
            size = wt.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not _k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return False
            path = buffer.value.lower()
            return "python" in path or "towaflow" in path
        finally:
            _k32.CloseHandle(handle)
    raise NotImplementedError("is_towaflow_process in _platform_win32 is for Windows")


def process_start_token(pid: int) -> str | None:  # pragma: no cover
    """A string that identifies the process `pid` for as long as it lives, or None when it cannot be told."""
    if sys.platform == "win32":
        handle = _open(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
        if handle is None:
            return None
        try:
            created, exited, kernel, user = (wt.FILETIME() for _ in range(4))
            if not _k32.GetProcessTimes(handle, created, exited, kernel, user):
                return None
            return f"win:{(created.dwHighDateTime << 32) | created.dwLowDateTime}"
        finally:
            _k32.CloseHandle(handle)
    raise NotImplementedError("process_start_token in _platform_win32 is for Windows")


def terminate_pid(pid: int) -> bool:  # pragma: no cover
    """End one process at once (`TerminateProcess`). Returns whether it was ended."""
    handle = _open(pid, _PROCESS_TERMINATE)
    if handle is None:
        return False
    try:
        return bool(_k32.TerminateProcess(handle, 1))
    finally:
        _k32.CloseHandle(handle)


def kill_process_tree(pid: int) -> bool:
    """End a process and everything it started (`taskkill /PID <pid> /T /F`). Returns whether it ended them;
    False when taskkill is missing, fails or takes too long."""
    try:
        done = subprocess.run(  # noqa: S603  # fixed Windows taskkill utility with integer pid
            ["taskkill", "/PID", str(pid), "/T", "/F"],  # noqa: S607  # fixed Windows taskkill utility
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def terminate_process_tree(pid: int) -> bool:
    """End a process and what it started, as far as the system allows (the tree first, the process alone when that
    cannot be done). Returns whether anything was ended."""
    return kill_process_tree(pid) or terminate_pid(pid)


# ---- a process and everything it starts -------------------------------------------------------------------------


class ProcessTree:
    """One child process and all it starts, ended together via a Windows Job Object with taskkill fallback."""

    def __init__(self, process: subprocess.Popen) -> None:  # pragma: no cover
        self.process = process
        self._job: Any = self._make_job(process)

    @staticmethod
    def popen_options() -> dict:  # pragma: no cover
        if sys.platform != "win32":
            raise NotImplementedError("ProcessTree.popen_options in _platform_win32 is for Windows")
        # CREATE_NEW_PROCESS_GROUP so a Ctrl+Break reaches only this tree; no DETACHED_PROCESS, which would make
        # a console child open a window of its own.
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}

    @staticmethod
    def _make_job(process: subprocess.Popen) -> Any:  # pragma: no cover
        if sys.platform == "win32":
            job = _k32.CreateJobObjectW(None, None)
            if not job:
                return None
            info = _ExtendedLimit()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _k32.SetInformationJobObject(
                job, _JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
            ):
                _k32.CloseHandle(job)
                return None
            if not _k32.AssignProcessToJobObject(job, int(process._handle)):  # type: ignore[attr-defined]
                # Failing is fine for a process that has already ended (it needs no job); a running one that could not
                # be assigned has its tree ended by kill() with taskkill instead.
                error = ctypes.get_last_error()
                if process.poll() is None:
                    logging.getLogger("towaflow.process").warning(
                        "process %s could not be put in a Job Object (error %s); its tree is ended with taskkill",
                        process.pid,
                        error,
                    )
                _k32.CloseHandle(job)
                return None
            return job
        return None

    def terminate(self) -> bool:  # pragma: no cover
        """Windows has no gentle tree signal; delegate directly to `kill()`."""
        return self.kill()

    def kill(self) -> bool:
        """The Job Object ends the tree; when there is none, when it fails or when the process is still there after
        it, `taskkill /T /F` ends the tree, and the process alone is the last resort."""
        ended = False
        if self._job is not None and _k32 is not None:
            ended = bool(_k32.TerminateJobObject(self._job, 1))
        if ended:
            try:
                self.process.wait(timeout=0.2)  # a killed process is gone in a moment; one that stays is not
            except subprocess.TimeoutExpired:
                ended = False
        if ended:
            return True
        if self.process.poll() is not None:
            return False  # already gone: there was nothing left to end
        if kill_process_tree(self.process.pid):
            return True
        try:
            self.process.kill()
        except OSError:
            return False
        return True

    def close(self) -> None:  # pragma: no cover
        if self._job is not None and _k32 is not None:
            _k32.CloseHandle(self._job)
            self._job = None


# ---- the stop signal of the daemon ------------------------------------------------------------------------------


class StopSignal:  # pragma: no cover
    """A named event a `towaflow stop` sets and the daemon waits on, because Windows has no SIGTERM that a process
    may handle (`os.kill(pid, SIGTERM)` there ends it at once, without cleaning up)."""

    def __init__(self, handle: Any) -> None:
        self._handle = handle

    @staticmethod
    def _name(pid: int) -> str:
        return f"Local\\towaflow-stop-{pid}"

    @classmethod
    def create(cls, pid: int) -> StopSignal:
        if sys.platform != "win32":
            raise NotImplementedError("StopSignal is for Windows")
        handle = _k32.CreateEventW(None, True, False, cls._name(pid))
        if not handle:
            raise OSError(ctypes.get_last_error(), "cannot create the stop event")
        return cls(handle)

    @classmethod
    def send(cls, pid: int) -> bool:
        """Signal the daemon `pid`. Returns False when it has no stop event (it is not running)."""
        if sys.platform != "win32":
            raise NotImplementedError("StopSignal is for Windows")
        handle = _k32.OpenEventW(_EVENT_MODIFY_STATE, False, cls._name(pid))
        if not handle:
            return False
        try:
            return bool(_k32.SetEvent(handle))
        finally:
            _k32.CloseHandle(handle)

    def wait(self, timeout_sec: float) -> bool:
        """Whether the signal was set within `timeout_sec`."""
        if self._handle is not None and _k32 is not None:
            return bool(_k32.WaitForSingleObject(self._handle, int(timeout_sec * 1000)) == _WAIT_OBJECT_0)
        return False

    def close(self) -> None:
        if self._handle is not None and _k32 is not None:
            _k32.CloseHandle(self._handle)
            self._handle = None


# ---- file locks ------------------------------------------------------------------------------------------------


def try_lock_fd(fd: int) -> None:  # pragma: no cover
    """Take an exclusive lock on the file without waiting. Raises OSError when another holder has it."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return
    raise NotImplementedError("try_lock_fd in _platform_win32 is for Windows")


def unlock_fd(fd: int) -> None:  # pragma: no cover
    """Release the lock of `try_lock_fd`. Closing the descriptor also does."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    raise NotImplementedError("unlock_fd in _platform_win32 is for Windows")
