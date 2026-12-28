"""Network validation and socket binding for the TowaFlow daemon."""

from __future__ import annotations
import os
import socket
from collections.abc import Callable
from . import auth, listener, platform
from .request_policy import PolicyError, RequestPolicy, proxy_may_front


class NetworkError(RuntimeError):
    """Invalid or unavailable daemon listener."""


def pid_alive(pid: int) -> bool:
    return platform.pid_alive(pid)


def daemon_alive(info: auth.DaemonInfo | None) -> bool:
    """Whether ``info`` describes the currently running TowaFlow daemon process."""
    if info is None or not pid_alive(info.pid):
        return False
    if info.start_token:
        current = platform.process_start_token(info.pid)
        if current is not None:
            return current == info.start_token
    return platform.is_towaflow_process(info.pid)


def validate_listener(
    host: str,
    *,
    allowed_hosts: tuple[str, ...],
    allow_from: tuple[str, ...] = (),
    proxy_from: tuple[str, ...] = (),
) -> bool:
    """Whether the listener faces the network; raises NetworkError when the settings do not fit it.

    ``allowed_hosts`` must be non-empty. ``allow_from`` is optional: left empty, any address may connect and the
    network (gateway, firewall) is expected to restrict it. When it is given and ``proxy_from`` is set on an exposed
    listener, every address in ``allow_from`` must lie inside ``proxy_from``, so nothing but the proxy can reach the
    listener."""
    if not isinstance(host, str) or not host.strip():
        raise NetworkError("host must be a non-empty string")
    try:
        exposed = listener.is_network_facing(host)
    except ValueError as exc:
        raise NetworkError(str(exc)) from exc
    if not allowed_hosts:
        raise NetworkError("allowed_hosts must not be empty")
    try:
        if proxy_from and allow_from and not proxy_may_front(exposed, allow_from, proxy_from):
            raise NetworkError(
                "when proxy_from is set on an exposed listener, every allow_from entry must lie inside proxy_from"
            )
        RequestPolicy(
            exposed=exposed,
            allowed_hosts=allowed_hosts,
            allow_from=allow_from,
            proxy_from=proxy_from,
        )
    except PolicyError as exc:
        raise NetworkError(str(exc)) from exc
    return exposed


def bind_listener(host: str, port: int, *, resolver: Callable = socket.getaddrinfo) -> socket.socket:
    target = host.strip().strip("[]")
    try:
        addresses = resolver(target, port, socket.AF_UNSPEC, socket.SOCK_STREAM, 0, socket.AI_PASSIVE)
    except OSError as exc:
        raise NetworkError(f"cannot resolve listen address {host!r}: {exc}") from exc
    last = None
    for family, kind, proto, _, address in addresses:
        sock = socket.socket(family, kind, proto)
        try:
            if os.name != "nt":  # on Windows SO_REUSEADDR lets a second socket take the same port
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
            sock.listen()
            return sock
        except OSError as exc:
            last = exc
            sock.close()
    raise NetworkError(f"cannot bind {host}:{port}: {last}")
