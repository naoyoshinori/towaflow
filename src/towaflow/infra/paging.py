"""Paging, sorting and search contracts shared by the services and Web API (docs/design/web-api.md)."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

MAX_PAGE_SIZE = 500
DEFAULT_PAGE_SIZE = 25


@dataclass(frozen=True)
class Page:
    """One page of a list: the items, and how many items the whole list (after filters and search) has."""

    items: list
    total: int


def total_pages(total: int, page_size: int) -> int:
    return 0 if total == 0 else math.ceil(total / page_size)


def clean_query(q: str | None) -> str | None:
    """The search text without surrounding space; none when nothing is left (no filter)."""
    if q is None:
        return None
    q = q.strip()
    return q or None


def choices(value, allowed: Sequence[str], name: str, error: type[Exception]) -> list[str] | None:
    """The values of a multi-value filter as a list without repeats; none when no value is given (no filter).

    `value` is one text or a list of texts (a repeated query parameter); a value outside `allowed` raises `error`."""
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    unique = list(dict.fromkeys(items))
    for item in unique:
        if item not in allowed:
            raise error(f"{name} must be one of: {', '.join(allowed)}")
    return unique or None


def ascii_lower(value: str | None) -> str:
    """What SQLite's lower() makes of the text (only A-Z change); none counts as empty text."""
    return "" if value is None else "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in value)


def matches(q: str | None, *values: str | None) -> bool:
    """The same search as `contains`, for lists that are filtered in Python."""
    q = clean_query(q)
    return q is None or any(ascii_lower(q) in ascii_lower(value) for value in values)


def slice_page(items: Sequence, page: int, page_size: int) -> Page:
    """The same for a list that was filtered and sorted in Python."""
    start = (page - 1) * page_size
    return Page(list(items[start : start + page_size]), len(items))


def python_order(items: list, sort: str, order: str | None, spec: dict[str, tuple[Callable, Callable, str]]) -> list:
    """Sort a list in Python with the same spec shape as `ordering` (key function, tie-break key, default direction)."""
    key, tie, default = spec[sort]
    return sorted(items, key=lambda item: (key(item), tie(item)), reverse=(order or default) == "desc")
