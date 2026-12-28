"""Shared low-level defensive I/O and strict ASCII integer parsing helpers."""

from __future__ import annotations

import os
from pathlib import Path


def parse_ascii_uint(raw: str | None) -> int | None:
    """Parse a strict non-empty ASCII unsigned integer string, or return None.

    Rejects empty strings, whitespace, negative signs, and non-ASCII Unicode digits (such as ``²``).
    """
    if raw is None or not raw or not raw.isascii() or not raw.isdigit():
        return None
    return int(raw)


def open_nofollow(path: Path | str, flags: int, mode: int = 0o600) -> int:
    """Open ``path`` with ``os.O_NOFOLLOW`` automatically ORed into ``flags`` when supported by the OS."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags | nofollow, mode)
