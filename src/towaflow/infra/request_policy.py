"""The network checks every request passes before routing (docs/design/security.md).

In order: the client address (``allow_from``), the ``Host`` header (``allowed_hosts``), the scheme (the connection's own
or a trusted proxy's ``X-Forwarded-Proto``) and the ``Origin`` header against the origin of the request itself. The
module holds no state and does no I/O, so every rule can be tested with plain values.
"""

from __future__ import annotations

from .safe_io import parse_ascii_uint

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_PORTS = {"http": 80, "https": 443}
LOOPBACK_NAMES = ("localhost", "127.0.0.1", "[::1]")
_NAME = re.compile(r"^[a-z0-9]([a-z0-9._-]*[a-z0-9])?$")


@dataclass(frozen=True)
class Refusal:
    status: int
    code: str
    message: str


class PolicyError(ValueError):
    """An invalid network setting."""


def parse_host(value: str) -> tuple[str, int | None] | None:
    """``name``, ``name:port``, ``[ipv6]`` or ``[ipv6]:port`` as ``(lowercase host, port or None)``; None if malformed.

    An IPv6 address is returned in its compressed form with brackets. A single trailing dot of a name is dropped."""
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None
        try:
            host = f"[{ipaddress.IPv6Address(value[1:end])}]"
        except ValueError:
            return None
        rest = value[end + 1 :]
        if not rest:
            return host, None
        port_text = rest[1:] if rest.startswith(":") else None
    else:
        name, colon, port_text = value.partition(":")
        host = name.lower().removesuffix(".")
        if not _NAME.match(host):
            return None
        if not colon:
            return host, None
    port = parse_ascii_uint(port_text)
    if port is None:
        return None
    return (host, port) if 1 <= port <= 65535 else None


def parse_origin(value: str) -> tuple[str, str, int] | None:
    """An ``Origin`` header as ``(scheme, host, port)`` with the standard port filled in; None unless it is one
    well-formed origin of the ``http`` or ``https`` scheme (``null``, a path, a user name and the like are refused)."""
    if not isinstance(value, str):
        return None
    scheme, separator, rest = value.partition("://")
    if (
        not separator
        or scheme not in DEFAULT_PORTS
        or not rest
        or "/" in rest
        or "?" in rest
        or "#" in rest
        or "@" in rest
    ):
        return None
    parsed = parse_host(rest)
    if parsed is None:
        return None
    host, port = parsed
    return scheme, host, port if port is not None else DEFAULT_PORTS[scheme]


def parse_networks(values: Sequence[str], what: str) -> tuple:
    try:
        return tuple(ipaddress.ip_network(value, strict=False) for value in values)
    except ValueError as exc:
        raise PolicyError(f"{what} contains an invalid address or network: {exc}") from exc


def _address(peer: str | None):
    try:
        address = ipaddress.ip_address(peer or "")
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _inside(address, networks) -> bool:
    return any(address.version == network.version and address in network for network in networks)


class RequestPolicy:
    """What one Daemon accepts. Built once at start-up from the effective network settings."""

    def __init__(
        self,
        *,
        exposed: bool,  # noqa: ARG002 - kept for caller clarity and API compatibility
        allowed_hosts: Sequence[str] = LOOPBACK_NAMES,
        allow_from: Sequence[str] = (),
        proxy_from: Sequence[str] = (),
        allowed_origins: Sequence[str] = (),
    ) -> None:
        self.allow_from = parse_networks(allow_from, "allow_from")
        self.proxy_from = parse_networks(proxy_from, "proxy_from")
        if not allowed_hosts:
            raise PolicyError("allowed_hosts must not be empty")
        self.allowed: list[tuple[str, int | None]] = []
        for entry in allowed_hosts:
            parsed = parse_host(entry)
            if parsed is None:
                raise PolicyError(f"allowed_hosts contains an invalid host: {entry!r}")
            self.allowed.append(parsed)
        origins: list[tuple[str, str, int]] = []
        for entry in allowed_origins:
            parsed_origin = parse_origin(entry)
            if parsed_origin is None:
                raise PolicyError(f"allowed_origins contains an invalid origin: {entry!r}")
            origins.append(parsed_origin)
        self.allowed_origins: frozenset[tuple[str, str, int]] = frozenset(origins)

    def is_allowed_origin(self, origin: str | None) -> bool:
        """True when ``origin`` matches an explicitly configured external UI origin."""
        if not origin or not self.allowed_origins:
            return False
        parsed = parse_origin(origin)
        return parsed is not None and parsed in self.allowed_origins

    def check(
        self,
        *,
        peer: str | None,
        hosts: Sequence[str],
        origins: Sequence[str],
        forwarded_proto: Sequence[str],
        connection_scheme: str,
    ) -> tuple[str, Refusal | None]:
        """The scheme of the request and, when a check fails, the refusal. Order: address, Host, Origin."""
        scheme = self.scheme(peer, forwarded_proto, connection_scheme)
        address = _address(peer)
        if self.allow_from and not (address is not None and (address.is_loopback or _inside(address, self.allow_from))):
            return scheme, Refusal(403, "forbidden", "this client address is not allowed")
        if len(hosts) != 1:
            return scheme, Refusal(400, "invalid_request", "exactly one Host header is required")
        parsed = parse_host(hosts[0])
        if parsed is None:
            return scheme, Refusal(400, "invalid_request", "the Host header is malformed")
        host, port = parsed
        effective_port = port if port is not None else DEFAULT_PORTS[scheme]
        if not any(name == host and (allowed is None or allowed == effective_port) for name, allowed in self.allowed):
            return scheme, Refusal(403, "forbidden", "this Host is not allowed")
        if origins:
            origin = parse_origin(origins[0]) if len(origins) == 1 else None
            if origin != (scheme, host, effective_port) and origin not in self.allowed_origins:
                return scheme, Refusal(403, "forbidden", "the Origin does not match this request")
        return scheme, None

    def scheme(self, peer: str | None, forwarded_proto: Sequence[str], connection_scheme: str) -> str:
        """``https`` or ``http``: the proxy's report when a trusted proxy made the connection, else the connection's."""
        if self.proxy_from and forwarded_proto:
            address = _address(peer)
            if address is not None and _inside(address, self.proxy_from):
                reported = forwarded_proto[-1].split(",")[-1].strip().lower()
                if reported in DEFAULT_PORTS:
                    return reported
        return connection_scheme if connection_scheme in DEFAULT_PORTS else "http"


def proxy_may_front(exposed: bool, allow_from: Sequence[str], proxy_from: Sequence[str]) -> bool:
    """With `allow_from` given, a network-facing listener behind a proxy is valid only when everything allowed to
    connect is a proxy address. Without `allow_from` the network is trusted to keep other clients away."""
    if not exposed or not allow_from or not proxy_from:
        return True
    allowed = parse_networks(allow_from, "allow_from")
    proxies = parse_networks(proxy_from, "proxy_from")
    return bool(allowed) and all(
        any(a.version == p.version and a.subnet_of(p) for p in proxies)
        for a in allowed  # type: ignore[arg-type]
    )
