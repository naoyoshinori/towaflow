"""SQLite-backed Idempotency-Key persistence and reservation policy for Web API v1."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import delete
from sqlalchemy.engine import CursorResult

from ..database import Database
from ..database.tables import IdempotencyKeyRow
from ..infra.clock import format_utc, now_utc, utc_now
from ..infra.errors import ConflictError

IDEMPOTENCY_TTL_SECONDS = 24 * 3600
IDEMPOTENCY_PRUNE_INTERVAL_SECONDS = 3600
IDEMPOTENCY_IN_PROGRESS = "in_progress"
IDEMPOTENCY_COMPLETED = "completed"


class IdempotencyConflict(ConflictError):
    """Raised when an Idempotency-Key is reused with a different request payload (HTTP 409)."""


class IdempotencyInProgress(IdempotencyConflict):
    """Raised when a request with the same Idempotency-Key is still running (HTTP 409)."""


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _expires_at(seconds: int = IDEMPOTENCY_TTL_SECONDS) -> str:
    return format_utc(utc_now() + timedelta(seconds=seconds))


class IdempotencyService:
    """SQLite-backed Idempotency-Key store with 24-hour TTL.

    A key is reserved (`in_progress`) before the request runs, then either completed with its 2xx response or
    released, so concurrent requests with one key run the operation once."""

    def __init__(self, database: Database, *, ttl_seconds: int = IDEMPOTENCY_TTL_SECONDS) -> None:
        self.database = database
        self.ttl_seconds = ttl_seconds

    def prune_expired(self) -> int:
        now = now_utc()
        with self.database.transaction() as session:
            result = session.execute(delete(IdempotencyKeyRow).where(IdempotencyKeyRow.expires_at <= now))
            return cast(CursorResult[Any], result).rowcount or 0

    def recover(self) -> int:
        """At Daemon start: drop expired keys and the reservations a stopped Daemon left in progress."""
        now = now_utc()
        with self.database.transaction() as session:
            result = session.execute(
                delete(IdempotencyKeyRow).where(
                    (IdempotencyKeyRow.expires_at <= now) | (IdempotencyKeyRow.status == IDEMPOTENCY_IN_PROGRESS)
                )
            )
            return cast(CursorResult[Any], result).rowcount or 0

    def reserve(self, principal: str, method: str, path: str, key: str, req_hash: str) -> tuple[int, str] | None:
        """Reserve the key for a request about to run (None), or return the stored response to replay.

        Raises IdempotencyConflict for a different payload and IdempotencyInProgress while the first request runs."""
        digest = _key_hash(key)
        now = now_utc()
        with self.database.transaction() as session:
            row = session.get(IdempotencyKeyRow, (digest, principal, method.upper(), path))
            if row is not None and row.expires_at > now:
                if row.request_hash != req_hash:
                    raise IdempotencyConflict("Idempotency-Key was already used with a different request payload")
                if row.status == IDEMPOTENCY_IN_PROGRESS or row.status_code is None or row.response_body is None:
                    raise IdempotencyInProgress("a request with this Idempotency-Key is still in progress")
                return row.status_code, row.response_body
            if row is None:
                row = IdempotencyKeyRow(key_hash=digest, principal=principal, method=method.upper(), path=path)
                session.add(row)
            row.request_hash = req_hash
            row.status = IDEMPOTENCY_IN_PROGRESS
            row.status_code = None
            row.response_body = None
            row.created_at = now
            row.expires_at = _expires_at(self.ttl_seconds)
            return None

    def complete(self, principal: str, method: str, path: str, key: str, status_code: int, response_body: str) -> None:
        with self.database.transaction() as session:
            row = session.get(IdempotencyKeyRow, (_key_hash(key), principal, method.upper(), path))
            if row is not None and row.status == IDEMPOTENCY_IN_PROGRESS:
                row.status = IDEMPOTENCY_COMPLETED
                row.status_code = status_code
                row.response_body = response_body

    def release(self, principal: str, method: str, path: str, key: str) -> None:
        """Free a reservation whose request did not succeed, so the key can be sent again."""
        with self.database.transaction() as session:
            session.execute(
                delete(IdempotencyKeyRow).where(
                    IdempotencyKeyRow.key_hash == _key_hash(key),
                    IdempotencyKeyRow.principal == principal,
                    IdempotencyKeyRow.method == method.upper(),
                    IdempotencyKeyRow.path == path,
                    IdempotencyKeyRow.status == IDEMPOTENCY_IN_PROGRESS,
                )
            )
