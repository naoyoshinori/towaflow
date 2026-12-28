"""Whether the configured bind address keeps the daemon on this computer or exposes it to the network.

The address alone decides (docs/design/security.md): there is no separate switch for remote
access. Loopback is the whole ``127.0.0.0/8``, ``::1`` and the IPv4-mapped loopback addresses; ``0.0.0.0``
and ``::`` are every interface, and any other address is that interface. A host name is resolved, and the listener
is network-facing if any resulting address is not loopback.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable

Resolver = Callable[[str], list[str]]


def is_loopback_address(address: str) -> bool:
    """Whether an IP address (text) is loopback: ``127.0.0.0/8``, ``::1`` or ``::ffff:127.0.0.0/104``."""
    ip = ipaddress.ip_address(address.strip().strip("[]").split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def resolve(name: str) -> list[str]:
    """The addresses a host name resolves to. Raises :class:`OSError` when it does not resolve."""
    return sorted({str(info[4][0]) for info in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)})


def is_network_facing(host: str, resolver: Resolver = resolve) -> bool:
    """True unless ``host`` (an address or a host name) is loopback only.

    ``0.0.0.0`` and ``::`` are network-facing. A name that cannot be resolved raises :class:`ValueError`."""
    given = host.strip().strip("[]")
    try:
        return not is_loopback_address(given)
    except ValueError:
        pass  # not an address: a host name
    try:
        addresses = resolver(given)
    except OSError as exc:
        raise ValueError(f"cannot resolve the listen address {host!r}: {exc}") from exc
    if not addresses:
        raise ValueError(f"the listen address {host!r} resolves to nothing")
    return any(not is_loopback_address(address) for address in addresses)
