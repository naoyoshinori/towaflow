"""Shell-free process execution for the v1 Agent and Workflow runtimes."""

from __future__ import annotations

import contextlib
import codecs
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from ..infra.executables import resolve_argv
from ..infra.platform import IS_WINDOWS, ProcessTree, group_alive, process_start_token
from .process_registry import ProcessRegistry

READ_BYTES = 65536
#: How much of each of stdout and stderr is kept in memory for the result (UTF-8 bytes; the start is kept). Output
#: past it is still read, so the child never blocks, and is still passed to `on_output`; the result says it was cut.
MAX_RETAINED_BYTES = 5 * 1024 * 1024
TAIL_CHARS = 4096  # the end of a stream is kept apart from its retained start, to read a final line from
READER_JOIN_SEC = 2.0  # how long to wait for a pipe to end once the process is gone

# Variables TowaFlow always keeps out of child processes regardless of env_policy or pass_env.
_WITHHELD = frozenset({"TOWAFLOW_LAUNCH_TOKEN"})

DEFAULT_ALLOWED_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TMPDIR",
        "TZ",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "VIRTUAL_ENV",
        "PYTHONPATH",
    }
)
WINDOWS_ALLOWED_ENV = frozenset(
    {"SYSTEMROOT", "COMSPEC", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "PATHEXT"}
)


@dataclass(frozen=True)
class EnvPolicy:
    """Controls which parent environment variables are inherited by child processes."""

    mode: str = "allowlist"
    pass_env: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.mode not in {"allowlist", "inherit"}:
            raise ValueError(f"unsupported env policy mode: {self.mode!r}")

    def filter(self, environ: Mapping[str, str] | None = None) -> dict[str, str]:
        source = os.environ if environ is None else environ
        if self.mode == "inherit":
            return {key: value for key, value in source.items() if key not in _WITHHELD}
        allowed = (
            DEFAULT_ALLOWED_ENV | (WINDOWS_ALLOWED_ENV if IS_WINDOWS else frozenset()) | frozenset(self.pass_env)
        ) - _WITHHELD
        return {key: value for key, value in source.items() if key in allowed}


@dataclass(frozen=True)
class ProcessResult:
    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_sec: float
    reason: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_tail: str = ""  # the last characters of stdout, whether or not the start was truncated


class ProcessRunner:
    def __init__(
        self,
        *,
        terminate_grace_sec: float = 2.0,
        poll_interval_sec: float = 0.05,
        max_retained_bytes: int = MAX_RETAINED_BYTES,
        registry: ProcessRegistry | None = None,
        env_policy: EnvPolicy | None = None,
    ):
        self.registry = registry  # records each process group until it ends (docs/design/security.md)
        self.max_retained_bytes = max_retained_bytes
        self.terminate_grace_sec = terminate_grace_sec
        self.poll_interval_sec = poll_interval_sec
        self.env_policy = env_policy or EnvPolicy()

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_sec: float | None = None,
        cancel: Event | None = None,
        environ: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        on_output: Callable[[str, str], None] | None = None,
        purpose: str = "process",
        max_retained_bytes: int | None = None,
    ) -> ProcessResult:
        """Run `argv` without a shell. `on_output(stream, text)` is called while it runs, with `stream` `stdout` or
        `stderr`: the order within a stream is kept, and a chunk is a read, not a line (a character split across
        reads is joined). `on_output` gets everything; the result carries up to `max_retained_bytes` (defaulting to
        `self.max_retained_bytes`, 0 disables RAM retention) and says in `stdout_truncated` / `stderr_truncated` when
        there was more."""
        if not argv or any(not isinstance(arg, str) or "\x00" in arg for arg in argv):
            raise ValueError("argv must contain non-NUL strings")
        work = Path(cwd)
        if not work.is_dir():
            return ProcessResult("start_error", None, "", "", 0.0, "working directory is unavailable")
        env = self._environment(environ, env_policy=self.env_policy, extra_env=extra_env)
        env["PWD"] = str(work.resolve())
        retained_limit = self.max_retained_bytes if max_retained_bytes is None else max_retained_bytes
        started = time.monotonic()
        try:
            process = subprocess.Popen(  # noqa: S603  # shell=False; argv validated via resolve_argv
                resolve_argv(argv),
                cwd=work,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **ProcessTree.popen_options(),
            )
        except OSError as exc:
            return ProcessResult("start_error", None, "", "", time.monotonic() - started, str(exc))
        tree: ProcessTree | None = None
        start_token = None
        record = None
        readers: list[_Reader] = []
        started_readers: list[_Reader] = []
        status = "exited"
        reason = None
        deadline = None if timeout_sec is None else started + timeout_sec
        try:
            tree = ProcessTree(process)
            start_token = None if IS_WINDOWS else process_start_token(process.pid)
            record = self.registry.register(process.pid, purpose) if self.registry is not None else None

            sink_lock = threading.Lock()
            readers = [
                _Reader("stdout", process.stdout, on_output, sink_lock, retained_limit),
                _Reader("stderr", process.stderr, on_output, sink_lock, retained_limit),
            ]
            for reader in readers:
                reader.start()
                started_readers.append(reader)

            while process.poll() is None:
                if cancel is not None and cancel.is_set():
                    status, reason = "cancelled", "process cancelled"
                    self._terminate_group(tree)
                    break
                if deadline is not None and timeout_sec is not None and time.monotonic() >= deadline:
                    seconds = int(timeout_sec) if float(timeout_sec).is_integer() else timeout_sec
                    status, reason = "timeout", f"command timed out after {seconds} seconds"
                    self._terminate_group(tree)
                    break
                time.sleep(self.poll_interval_sec)
            self._wait_after_kill(process)
        finally:
            if tree is not None:
                if (
                    process.poll() is None
                ):  # an error ended the wait while the process still ran: it must not outlive the run
                    self._terminate_group(tree)
                held = [reader for reader in started_readers if not reader.finish(READER_JOIN_SEC)]
                if held:
                    # A descendant outlived the process and still holds its pipe. The group is this run's own (it was
                    # started in a new session), and it is alive while a pipe is held, so its id cannot have been
                    # reused.
                    tree.kill()
                    for reader in held:
                        reader.finish(READER_JOIN_SEC)
                if len(started_readers) < 2:
                    for stream in (process.stdout, process.stderr):
                        if stream is not None:
                            with contextlib.suppress(OSError):
                                stream.close()
                self._cleanup_remaining_group(tree, start_token)
                tree.close()
            else:
                if process.poll() is None:
                    process.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=self.terminate_grace_sec)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        with contextlib.suppress(OSError):
                            stream.close()
            # a process that could not be confirmed gone stays recorded, for the next start to end
            if self.registry is not None and record is not None and process.poll() is not None:
                self.registry.release(record)
        return ProcessResult(
            status,
            process.returncode,
            readers[0].text(),
            readers[1].text(),
            time.monotonic() - started,
            reason,
            readers[0].truncated,
            readers[1].truncated,
            readers[0].tail,
        )

    def _terminate_group(self, tree: ProcessTree) -> None:
        if not tree.terminate():
            return
        try:
            tree.process.wait(timeout=self.terminate_grace_sec)
            return
        except subprocess.TimeoutExpired:
            pass
        tree.kill()
        self._wait_after_kill(tree.process)

    def _wait_after_kill(self, process: subprocess.Popen) -> None:
        """Wait a bounded time for the process to be reaped; one that stays is reported, never waited for."""
        try:
            process.wait(timeout=min(2.0, max(0.2, self.terminate_grace_sec)))
        except subprocess.TimeoutExpired:
            logging.getLogger("towaflow.process").warning("process %s did not end after it was killed", process.pid)

    def _cleanup_remaining_group(self, tree: ProcessTree, start_token: str | None) -> None:
        """Stop any descendant left in the process group after the leader exited (e.g., stdio-detached children)."""
        if IS_WINDOWS:  # tree.close() closes the Job Object with KILL_ON_JOB_CLOSE
            return
        pgid = tree.process.pid
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        current = process_start_token(pgid)
        if current is not None and (start_token is None or current != start_token):
            return  # the PID belongs to another process now
        if not group_alive(pgid):
            return
        if not tree.terminate():
            return
        deadline = time.monotonic() + self.terminate_grace_sec
        while time.monotonic() < deadline:
            if not group_alive(pgid):
                return
            time.sleep(self.poll_interval_sec)
        if group_alive(pgid):
            tree.kill()

    @staticmethod
    def _environment(
        environ: Mapping[str, str] | None,
        *,
        env_policy: EnvPolicy | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        policy = env_policy or EnvPolicy()
        env = policy.filter(environ)
        if extra_env:
            for key, value in extra_env.items():
                if key not in _WITHHELD:
                    env[key] = value
        return env


class _Reader(threading.Thread):
    """Drains one pipe, so a full pipe never blocks the child. Passes everything on as it arrives and keeps the first
    `limit` bytes of it."""

    def __init__(self, name: str, pipe, sink, sink_lock: threading.Lock, limit: int) -> None:
        super().__init__(name=f"process-{name}", daemon=True)
        self.stream, self.pipe, self.sink, self.sink_lock = name, pipe, sink, sink_lock
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.parts: list[str] = []
        self.limit, self.kept, self.truncated = limit, 0, False
        self.tail = ""

    def run(self) -> None:
        fd = self.pipe.fileno()
        while True:
            try:
                data = os.read(fd, READ_BYTES)
            except OSError:
                break
            if not data:
                break
            self._emit(self.decoder.decode(data))
        self._emit(self.decoder.decode(b"", final=True))
        with contextlib.suppress(OSError):
            self.pipe.close()

    def _emit(self, text: str) -> None:
        if not text:
            return
        self.tail = (self.tail + text)[-TAIL_CHARS:]
        self._keep(text)
        if self.sink is not None:
            # A failing listener must not stop the child from being drained.
            with contextlib.suppress(Exception), self.sink_lock:
                self.sink(self.stream, text)

    def _keep(self, text: str) -> None:
        if self.limit <= 0 or self.truncated:
            return
        size = len(text.encode("utf-8"))
        if self.kept + size <= self.limit:
            self.parts.append(text)
            self.kept += size
            return
        # cut at a character boundary inside the room that is left
        room = self.limit - self.kept
        self.parts.append(text.encode("utf-8")[:room].decode("utf-8", errors="ignore"))
        self.kept, self.truncated = self.limit, True

    def finish(self, wait_sec: float) -> bool:
        """The process is gone. A grandchild that outlived it may still hold the pipe open: stop waiting for it after a
        while. The reader closes the pipe itself when it ends; closing it from here could hit a reused descriptor.
        Returns whether the reader has ended."""
        self.join(wait_sec)
        return not self.is_alive()

    def text(self) -> str:
        return "".join(self.parts)
