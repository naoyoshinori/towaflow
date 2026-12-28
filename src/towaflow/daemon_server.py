"""Socket and uvicorn lifecycle for the approved v1 daemon."""

from __future__ import annotations

from typing import TYPE_CHECKING
import contextlib
import dataclasses
import logging
import os
import socket
import threading
from collections.abc import Mapping
from pathlib import Path
from .infra import auth
from .app import create_app
from .config.runtime import RuntimeConfig, load_runtime_config
from .infra.logs import configure_logging, event
from .infra.network import NetworkError, bind_listener, daemon_alive, validate_listener
from .infra.platform import StopSignal, process_start_token, try_lock_fd, unlock_fd
from .infra.request_policy import RequestPolicy, parse_host
from .execution.turn_credentials import Endpoint

if TYPE_CHECKING:
    from fastapi import FastAPI
    import uvicorn


class ServiceError(NetworkError):
    """Daemon lifecycle error."""


@dataclasses.dataclass
class Daemon:
    server: uvicorn.Server
    sock: socket.socket
    info: auth.DaemonInfo
    state_dir: Path
    exposed: bool
    address: str
    app: FastAPI | None = None
    stop_signal: StopSignal | None = None  # Windows: the event `towaflow stop` sets
    lock_fd: int | None = None
    _closed: bool = False
    _waiter: threading.Thread | None = None

    def run(self) -> None:
        try:
            event(
                "system",
                "Daemon started",
                pid=self.info.pid,
                address=f"{self.info.scheme}://{auth.format_host_port(self.info.listen, self.info.port)}",
            )
            # Publish daemon.json only after startup is logged and cleanup is armed in this try/finally.
            auth.write_daemon_file(self.state_dir, self.info)
            if self.stop_signal is not None:
                self._waiter = threading.Thread(target=self._wait_for_stop, name="daemon-stop", daemon=True)
                self._waiter.start()
            self.server.run(sockets=[self.sock])
        finally:
            self.close()

    def _wait_for_stop(self) -> None:
        """Windows: end the server when `towaflow stop` sets the event (the counterpart of SIGTERM)."""
        while not self._closed and self.stop_signal is not None:
            if self.stop_signal.wait(0.5):
                if self._closed:
                    return
                if self.app is not None:
                    self.app.state.notifier.close_all()  # open event streams would keep the shutdown waiting
                self.server.should_exit = True
                return

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        waiter, self._waiter = self._waiter, None
        if waiter is not None and waiter is not threading.current_thread():
            waiter.join(2.0)  # it looks at _closed every half second
        if self.stop_signal is not None:
            self.stop_signal.close()
            self.stop_signal = None
        auth.remove_daemon_file(self.state_dir, expected_pid=self.info.pid)
        self.sock.close()
        database = getattr(self.app.state, "database", None) if self.app is not None else None
        if database is not None:
            database.close()
        lock_fd, self.lock_fd = self.lock_fd, None
        if lock_fd is not None:
            with contextlib.suppress(OSError):
                unlock_fd(lock_fd)
            with contextlib.suppress(OSError):
                os.close(lock_fd)


def _host_header(allowed_hosts: tuple[str, ...], port: int) -> str:
    """The Host the CLI sends and the link shows: the first allowed host (with the port when it has none); empty when
    nothing is configured, which keeps 127.0.0.1."""
    if not allowed_hosts:
        return ""
    first = allowed_hosts[0]
    parsed = parse_host(first)
    return first if parsed is not None and parsed[1] is not None else f"{first}:{port}"


def _check_effective_options(host: str, port: int) -> None:
    """Validate CLI-overridable options alongside config.toml settings."""
    if not isinstance(host, str) or not host.strip():
        raise ServiceError("host must be a non-empty string")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ServiceError("port must be an integer from 0 to 65535")


def _release_lock(lock_fd: int | None) -> None:
    if lock_fd is None:
        return
    with contextlib.suppress(OSError):
        unlock_fd(lock_fd)
    with contextlib.suppress(OSError):
        os.close(lock_fd)


def validate_start(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    port: int | None = None,
    host: str | None = None,
) -> tuple[RuntimeConfig, str, int, bool]:
    """Validate configuration, database existence, and listener settings before creating files or stopping a daemon."""
    config = load_runtime_config(home=home, environ=environ)
    database_path = config.home / "towaflow.db"
    if not database_path.is_file():
        raise ServiceError(f"database not found: {database_path}; run 'towaflow init' first")
    base = config.daemon
    eff_port = base.port if port is None else port
    eff_host = base.host if host is None else host
    _check_effective_options(eff_host, eff_port)
    try:
        exposed = validate_listener(
            eff_host,
            allowed_hosts=base.allowed_hosts,
            allow_from=base.allow_from,
            proxy_from=base.proxy_from,
        )
    except NetworkError as exc:
        raise ServiceError(str(exc)) from exc
    return config, eff_host, eff_port, exposed


def build(
    *,
    home: Path | None = None,
    environ: Mapping[str, str] | None = None,
    port: int | None = None,
    host: str | None = None,
    console: bool = False,
) -> Daemon:
    """Bind and publish the current daemon."""
    import uvicorn

    config, eff_host, eff_port, exposed = validate_start(home=home, environ=environ, port=port, host=host)
    config.home.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(config.home, 0o700)

    lock_path = config.home / "daemon.lock"
    opened_lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try_lock_fd(opened_lock_fd)
    except OSError as exc:
        os.close(opened_lock_fd)
        existing = auth.read_daemon_file(config.home)
        if existing is not None:
            raise ServiceError(
                f"a daemon is already running for this database (pid {existing.pid}, port {existing.port})"
            ) from exc
        raise ServiceError("another daemon is already starting or running for this database") from exc

    lock_fd: int | None = opened_lock_fd
    sock = None
    app = None
    stop_signal = None
    try:
        existing = auth.read_daemon_file(config.home)
        if existing is not None and daemon_alive(existing):
            raise ServiceError(
                f"a daemon is already running for this database (pid {existing.pid}, port {existing.port})"
            )
        configure_logging(config.home, config.logging, console=console)
        base = config.daemon
        if exposed and not base.allow_from:
            event(
                "daemon",
                "the listener faces the network and no client address is restricted; restrict it with the gateway "
                "or the firewall, or with allow_from",
                level=logging.WARNING,
            )
        if config.security.env_policy == "inherit" and config.security.pass_env:
            event(
                "daemon",
                "security.pass_env has no effect when security.env_policy is 'inherit'",
                level=logging.WARNING,
            )
        sock = bind_listener(eff_host, eff_port)
        actual_port = int(sock.getsockname()[1])
        scheme = "https" if base.tls_cert else "http"
        policy = RequestPolicy(
            exposed=exposed,
            allowed_hosts=base.allowed_hosts,
            allow_from=base.allow_from,
            proxy_from=base.proxy_from,
            allowed_origins=config.ui.allowed_origins,
        )
        created_app = create_app(policy=policy, config=config)
        app = created_app

        class Server(uvicorn.Server):
            def handle_exit(self, sig, frame):
                # Close all SSE streams (/events and /agent-events) and signal execution cancellation before uvicorn
                # drains open connections, so graceful shutdown cannot deadlock waiting on active turns.
                for callback in (
                    created_app.state.notifier.close_all,
                    created_app.state.turns.close_all,
                    created_app.state.chat_agent.request_shutdown,
                    created_app.state.queue_worker.request_shutdown,
                    created_app.state.acp_pool.request_shutdown,
                ):
                    with contextlib.suppress(Exception):
                        callback()
                super().handle_exit(sig, frame)

        server = Server(
            uvicorn.Config(
                created_app,
                log_level=config.logging.level.lower(),
                log_config=None,  # logs.configure_logging owns the handlers
                ssl_certfile=str(base.tls_cert) if base.tls_cert else None,
                ssl_keyfile=str(base.tls_key) if base.tls_key else None,
                proxy_headers=False,  # the request policy reads X-Forwarded-Proto itself, from trusted proxies only
            )
        )
        bound_host = sock.getsockname()[0]
        if bound_host == "0.0.0.0":  # noqa: S104  # map wildcard bind address to loopback URL
            connect = "127.0.0.1"
        elif bound_host == "::":
            connect = "::1"
        else:
            connect = bound_host
        listen_host = eff_host.strip().strip("[]")
        info = auth.DaemonInfo(
            actual_port,
            os.getpid(),
            startup_token=config.launch_token,
            connect=connect,
            scheme=scheme,
            listen=listen_host,
            host_header=_host_header(base.allowed_hosts, actual_port),
            start_token=process_start_token(os.getpid()) or "",
        )
        address = f"{scheme}://{auth.format_host_port(connect, actual_port)}"
        app.state.turns.credentials.endpoint = Endpoint(
            address, info.host_header, tls_cert=str(base.tls_cert) if base.tls_cert else ""
        )
        if os.name == "nt":  # the event exists before the file that tells `towaflow stop` where to look
            stop_signal = StopSignal.create(os.getpid())
        return Daemon(
            server, sock, info, config.home, exposed, address, app=created_app, stop_signal=stop_signal, lock_fd=lock_fd
        )
    except BaseException:
        if stop_signal is not None:
            stop_signal.close()
        if sock is not None:
            sock.close()
        auth.remove_daemon_file(config.home, expected_pid=os.getpid())
        if app is not None:
            app.state.database.close()
        _release_lock(lock_fd)
        raise
