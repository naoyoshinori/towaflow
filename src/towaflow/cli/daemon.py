"""``towaflow start|restart|stop|status``: the daemon (web interface and API)."""

from __future__ import annotations

from typing import Any
import argparse
import os
import sys
from pathlib import Path

from .common import CliError, default_home
import contextlib


def _log_tail_since(log_path: Path, start_offset: int) -> list[str]:
    """Read the last 5 non-empty lines written since ``start_offset`` (without loading huge log histories)."""
    if not log_path.exists():
        return []
    try:
        with log_path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            offset = 0 if size < start_offset else start_offset
            begin = max(offset, size - 65536)
            stream.seek(begin, os.SEEK_SET)
            text = stream.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()][-5:]


def _wait_process_end(child) -> None:
    import subprocess

    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        child.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=5)


def _start_in_background(args: argparse.Namespace) -> int:
    import subprocess
    import time

    from ..infra import auth
    from ..daemon_server import validate_start
    from ..infra.network import daemon_alive

    port = getattr(args, "port", None)
    host = getattr(args, "host", None)
    config, _, _, _ = validate_start(home=default_home(), port=port, host=host)
    state_dir = config.home
    existing = auth.read_daemon_file(state_dir)
    if existing is not None and daemon_alive(existing):
        raise CliError(f"a daemon is already running for this database (pid {existing.pid}, port {existing.port})")
    command = [sys.executable, "-m", "towaflow", "start", "--no-console"]
    for flag, value in (("--port", port), ("--host", host)):
        if value is not None:
            command += [flag, str(value)]
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(state_dir, 0o700)
    log_path = state_dir / "daemon.log"
    start_offset = log_path.stat().st_size if log_path.exists() else 0
    # The daemon writes daemon.log itself (appending, rotated). Its standard error is appended too, so that a failure
    # before logging starts is not lost; its standard output (which shows the start-up address) goes nowhere.
    log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)  # the log may show addresses
    try:
        options: dict[str, Any]
        if sys.platform == "win32":  # no new session, no CREATE_NO_WINDOW: the daemon must not die with this console
            options = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            options = {"start_new_session": True}
        child = subprocess.Popen(  # noqa: S603  # spawns current Python interpreter with fixed args
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log_fd, **options
        )
    finally:
        os.close(log_fd)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        info = auth.read_daemon_file(state_dir)
        if info is not None and info.pid == child.pid:
            print("TowaFlow is running")
            print()
            print("Process")
            print(f"  PID: {info.pid}")
            print()
            print("Network")
            print(f"  Listening address: {info.scheme}://{auth.format_host_port(info.listen, info.port)}")
            print()
            print("Browser")
            print(f"  URL: {info.link()}")
            print()
            print("Log")
            print(f"  Path: {log_path}")
            print()
            print("To stop")
            print("  towaflow stop")
            return 0
        if child.poll() is not None:
            break
        time.sleep(0.1)
    _wait_process_end(child)
    tail = _log_tail_since(log_path, start_offset)
    raise CliError("the daemon did not start:\n  " + "\n  ".join(tail or ["(no output; see " + str(log_path) + ")"]))


def cmd_daemon_stop(args: argparse.Namespace) -> int:
    import signal
    import time

    from ..infra import auth
    from ..infra.network import daemon_alive

    del args
    state_dir = default_home()
    info = auth.read_daemon_file(state_dir)
    if info is None:
        print("no daemon is running for this database")
        return 0
    if not daemon_alive(info):
        auth.remove_daemon_file(state_dir, expected_pid=info.pid)
        print("no daemon is running (removed a stale file)")
        return 0
    if os.name == "nt":  # SIGTERM would end the daemon at once there: ask it through its stop event instead
        from ..infra.platform import StopSignal

        if not StopSignal.send(info.pid):
            raise CliError(f"the daemon (pid {info.pid}) has no stop event; end the process by hand")
    else:
        try:
            os.kill(info.pid, signal.SIGTERM)  # the daemon stops its jobs and removes the file itself
        except ProcessLookupError:
            auth.remove_daemon_file(state_dir, expected_pid=info.pid)
            print("daemon stopped")
            return 0
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if not daemon_alive(info):
            auth.remove_daemon_file(state_dir, expected_pid=info.pid)
            print("daemon stopped")
            return 0
        time.sleep(0.2)
    raise CliError(f"the daemon (pid {info.pid}) did not stop within 40 seconds")


def cmd_daemon_status(args: argparse.Namespace) -> int:
    from ..infra import auth
    from ..infra.network import daemon_alive

    del args
    info = auth.read_daemon_file(default_home())
    if info is None or not daemon_alive(info):
        print("not running")
        return 3  # like `systemctl is-active`: scripts can tell
    print("TowaFlow is running")
    print()
    print("Process")
    print(f"  PID: {info.pid}")
    print()
    print("Network")
    print(f"  Listening address: {info.scheme}://{auth.format_host_port(info.listen, info.port)}")
    print()
    print("Browser")
    print(f"  URL: {info.link()}")
    return 0


def cmd_daemon_start(args: argparse.Namespace) -> int:
    from ..infra import auth
    from ..daemon_server import build

    if args.background:
        return _start_in_background(args)

    daemon = build(
        home=default_home(),
        port=args.port,
        host=args.host,
        console=not getattr(args, "no_console", False),
    )
    try:
        print("TowaFlow is running")
        print()
        print("Network")
        listen = auth.format_host_port(daemon.info.listen, daemon.info.port)
        print(f"  Listening address: {daemon.info.scheme}://{listen}")
        print()
        print("Browser")
        print(f"  URL: {daemon.info.link()}")  # the token signs the browser in once
        print()
        print("To stop")
        print("  Press Ctrl+C", flush=True)
        daemon.run()
    except KeyboardInterrupt:  # uvicorn finishes its shutdown (token file removed, jobs stopped), then re-raises Ctrl-C
        print("daemon stopped")
    finally:
        daemon.close()
    return 0


def cmd_daemon_restart(args: argparse.Namespace) -> int:
    from ..infra import auth
    from ..daemon_server import validate_start

    config, _, _, _ = validate_start(home=default_home())
    if auth.read_daemon_file(config.home) is not None:
        cmd_daemon_stop(args)
    args.background = True
    return _start_in_background(args)
