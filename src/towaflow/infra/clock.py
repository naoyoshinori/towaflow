"""The one place that makes and reads the timestamps TowaFlow stores.

A stored timestamp is UTC text with a fixed width (millisecond precision) and a ``Z`` suffix
(``2026-11-14T12:34:56.789Z``). Because the width is fixed and the zone is always UTC, two stored timestamps compare
correctly as text. That only holds for text this module made, so any timestamp that comes from outside (an API field,
a command-line option) goes through :func:`normalize_utc` before it is stored or compared.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime


def _system_utc_now() -> datetime:
    return datetime.now(UTC)


_clock: Callable[[], datetime] = _system_utc_now


def utc_now() -> datetime:
    """The current time as an aware UTC ``datetime``."""
    moment = _clock()
    if moment.tzinfo is None:
        raise ValueError("a datetime without a time zone cannot be used as UTC now")
    return moment.astimezone(UTC)


@contextmanager
def override_clock(provider: Callable[[], datetime]) -> Iterator[None]:
    """Temporarily replace the UTC clock source used by :func:`utc_now` and :func:`now_utc`."""
    global _clock
    previous = _clock
    _clock = provider
    try:
        yield
    finally:
        _clock = previous


def now_utc() -> str:
    """The current time as stored text."""
    return format_utc(utc_now())


def format_utc(moment: datetime) -> str:
    """An aware ``datetime`` as stored text (millisecond precision, UTC)."""
    if moment.tzinfo is None:
        raise ValueError("a datetime without a time zone cannot be stored")
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc(text: str) -> datetime:
    """Stored or incoming ISO 8601 text as an aware UTC ``datetime``.

    The text must carry its time zone (``Z`` or an offset such as ``+09:00``); a date alone or a time without a zone is
    ambiguous and refused with :class:`ValueError`.
    """
    if not isinstance(text, str):
        raise ValueError("a timestamp must be text")
    candidate = text.strip()
    if "T" not in candidate and " " not in candidate:
        raise ValueError(f"not a date and time with a time zone: {text!r}")
    try:
        # fromisoformat accepts a trailing capital Z, not a lowercase one
        moment = datetime.fromisoformat(candidate[:-1] + "Z" if candidate.endswith("z") else candidate)
    except ValueError:
        raise ValueError(f"not an ISO 8601 date and time: {text!r}") from None
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"the time zone is missing (use Z or an offset such as +09:00): {text!r}")
    return moment.astimezone(UTC)


def normalize_utc(text: str) -> str:
    """Incoming ISO 8601 text as stored text: UTC, millisecond precision, ``Z``."""
    return format_utc(parse_utc(text))
