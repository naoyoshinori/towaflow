"""Unified list envelopes and pagination helpers (Option B) for Web API v1."""

from __future__ import annotations

import base64
import json
from typing import Literal

from fastapi import Query
from pydantic import BaseModel

from ..infra.clock import normalize_utc
from ..infra.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page, total_pages
from ..infra.errors import DomainError

PageNumber = Query(default=1, ge=1)
PageSize = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
CursorLimit = Query(default=50, ge=1, le=200)
StreamLimit = Query(default=200, ge=1, le=500)
SortOrder = Literal["asc", "desc"]


class CursorError(DomainError):
    """Raised when a client sends an invalid opaque cursor token."""


class PagedResponse[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int


class CursorPageInfo(BaseModel):
    has_more: bool
    next_cursor: str | None


class CursorResponse[T](BaseModel):
    items: list[T]
    page_info: CursorPageInfo


class StreamPageInfo(BaseModel):
    has_more: bool
    next_after_id: int | None


class StreamResponse[T](BaseModel):
    items: list[T]
    page_info: StreamPageInfo


class ListResponse[T](BaseModel):
    items: list[T]


def paged(result: Page, page: int, page_size: int, items: list | None = None) -> dict:
    """The response body for `result`; `items` replaces the service's items when the route has to shape them."""
    return {
        "items": result.items if items is None else items,
        "total": result.total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages(result.total, page_size),
    }


def encode_cursor(updated_at: str, key: int) -> str:
    """Encode `(updated_at, key)` into an opaque URL-safe base64 cursor token."""
    raw = json.dumps({"u": updated_at, "k": key}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> tuple[str, int]:
    """Decode an opaque cursor token into `(normalized_updated_at, key)`, or raise CursorError."""
    if not isinstance(token, str) or not token or len(token) > 512:
        raise CursorError("invalid cursor")
    try:
        padding = "=" * (-len(token) % 4)
        decoded = base64.urlsafe_b64decode(token.encode("ascii") + padding.encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CursorError("invalid cursor") from None
    if not isinstance(data, dict) or set(data) != {"u", "k"}:
        raise CursorError("invalid cursor")
    updated_at, key = data["u"], data["k"]
    if not isinstance(updated_at, str) or isinstance(key, bool) or not isinstance(key, int) or key < 1:
        raise CursorError("invalid cursor")
    try:
        normalized = normalize_utc(updated_at)
    except ValueError:
        raise CursorError("invalid cursor") from None
    return normalized, key


def encode_knowledge_cursor(
    *, updated_at: str, key: int, pinned_at: str | None = None, pin_order: int | None = None
) -> str:
    """Encode a Knowledge pagination cursor (standard unpinned cursor or pinned-section sort key)."""
    if pinned_at is None:
        return encode_cursor(updated_at, key)
    raw = json.dumps(
        {"p": True, "o": pin_order, "t": pinned_at, "u": updated_at, "k": key},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_knowledge_cursor(token: str) -> tuple[bool, int | None, str | None, str, int]:
    """Decode a Knowledge cursor into `(is_pinned, pin_order, pinned_at, updated_at, id)`."""
    if not isinstance(token, str) or not token or len(token) > 512:
        raise CursorError("invalid cursor")
    try:
        padding = "=" * (-len(token) % 4)
        decoded = base64.urlsafe_b64decode(token.encode("ascii") + padding.encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CursorError("invalid cursor") from None
    if not isinstance(data, dict):
        raise CursorError("invalid cursor")
    keys = set(data)
    if keys == {"u", "k"}:
        updated_at, key = decode_cursor(token)
        return False, None, None, updated_at, key
    if keys != {"p", "o", "t", "u", "k"}:
        raise CursorError("invalid cursor")
    pinned, pin_order, pinned_at, updated_at, key = data["p"], data["o"], data["t"], data["u"], data["k"]
    if pinned is not True:
        raise CursorError("invalid cursor")
    if pin_order is not None and (isinstance(pin_order, bool) or not isinstance(pin_order, int)):
        raise CursorError("invalid cursor")
    if (
        not isinstance(pinned_at, str)
        or not isinstance(updated_at, str)
        or isinstance(key, bool)
        or not isinstance(key, int)
        or key < 1
    ):
        raise CursorError("invalid cursor")
    try:
        norm_pinned = normalize_utc(pinned_at)
        norm_updated = normalize_utc(updated_at)
    except ValueError:
        raise CursorError("invalid cursor") from None
    return True, pin_order, norm_pinned, norm_updated, key


def cursor_envelope(items: list, *, has_more: bool, next_cursor: str | None) -> dict:
    return {
        "items": items,
        "page_info": {"has_more": has_more, "next_cursor": next_cursor if has_more else None},
    }


def stream_envelope(items: list, *, has_more: bool, next_after_id: int | None) -> dict:
    return {
        "items": items,
        "page_info": {"has_more": has_more, "next_after_id": next_after_id},
    }
