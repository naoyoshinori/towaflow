"""Optimistic concurrency (ETag / If-Match) and Idempotency-Key HTTP helpers for Web API v1."""

from __future__ import annotations

import hashlib
import json
import re

from fastapi import Request, Response

from ..infra.errors import DomainError
from ..infra.versioning import VersionConflict

_ETAG_RE = re.compile(r'^(?:W/)?"v(\d+)"$')

# Non-idempotent POST endpoints supporting Idempotency-Key (excludes /tokens, /auth/session, /events/ticket).
IDEMPOTENT_POST_PATTERNS = (
    re.compile(r"^/api/v1/workspaces$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/tasks$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/chats$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/chats/\d+/messages$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/chats/\d+/tasks$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/queues$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/jobs$"),
    re.compile(r"^/api/v1/knowledge$"),
    re.compile(r"^/api/v1/knowledge/\d+/duplicate$"),
    re.compile(r"^/api/v1/agent-tools$"),
    re.compile(r"^/api/v1/agent-presets$"),
    re.compile(r"^/api/v1/workspaces/[^/]+/workflows$"),
)


class PreconditionFailed(VersionConflict):
    """Raised when an If-Match header is malformed or fails to match the current resource version (HTTP 412)."""


class IdempotencyError(DomainError):
    """Raised for a malformed Idempotency-Key header (HTTP 400)."""


def etag_for(version: int) -> str:
    return f'"v{version}"'


def set_etag(response: Response, version: int) -> None:
    response.headers["ETag"] = etag_for(version)


def parse_if_match(header: str | None) -> list[int | str] | None:
    """Parse an If-Match header into a list of versions or '*' (None when header is absent)."""
    if header is None:
        return None
    raw = header.strip()
    if not raw:
        raise PreconditionFailed("If-Match header must not be empty")
    if raw == "*":
        return ["*"]
    values: list[int | str] = []
    for part in raw.split(","):
        etag = part.strip()
        if etag == "*":
            values.append("*")
            continue
        match = _ETAG_RE.fullmatch(etag)
        if not match:
            raise PreconditionFailed(f"invalid If-Match entity tag: {etag!r}")
        values.append(int(match.group(1)))
    return values


def if_match_header(request: Request) -> str | None:
    return request.headers.get("if-match")


def supports_idempotency(method: str, path: str) -> bool:
    return method.upper() == "POST" and any(pattern.fullmatch(path) for pattern in IDEMPOTENT_POST_PATTERNS)


def validate_idempotency_key(raw: str) -> str:
    if (
        not isinstance(raw, str)
        or not 1 <= len(raw) <= 128
        or raw != raw.strip()
        or any(not (32 <= ord(ch) <= 126) for ch in raw)
    ):
        raise IdempotencyError("Idempotency-Key must be 1 to 128 printable ASCII characters")
    return raw


def hash_request_body(body: bytes) -> str:
    canonical = body
    if body:
        try:
            loaded = json.loads(body.decode("utf-8"))
            canonical = json.dumps(loaded, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except (UnicodeDecodeError, ValueError):
            canonical = body
    return hashlib.sha256(canonical).hexdigest()
