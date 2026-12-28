"""Generic namespaced JSON preference store for Web UIs and third-party clients.

The backend treats preference values as opaque, size-bounded JSON and never branches domain logic on any client
preference. Built-in Web UI uses the ``towaflow.web`` namespace.
"""

from __future__ import annotations

from .audit import record_audit

import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from ..infra.clock import now_utc
from ..database import Database
from ..database.tables import ClientPreferenceRow
from ..infra.errors import DomainError

MAX_VALUE_BYTES = 8192
MAX_KEY_LENGTH = 128
MAX_KEYS_PER_NAMESPACE = 200
_NAMESPACE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")


class ClientPreferenceError(DomainError):
    """Invalid namespace, key, or value in client preferences."""


@dataclass(frozen=True)
class ClientPreferenceNamespace:
    namespace: str
    values: dict[str, Any]
    updated_at: str | None


def validate_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not _NAMESPACE_RE.fullmatch(namespace):
        raise ClientPreferenceError(
            "namespace must be 1 to 64 lowercase ASCII letters, digits, '.', '_' or '-', "
            "starting and ending with a letter or digit"
        )
    return namespace


def validate_key(key: str) -> str:
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or len(key) > MAX_KEY_LENGTH
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in key)
    ):
        raise ClientPreferenceError(
            f"preference key must be 1 to {MAX_KEY_LENGTH} printable characters without outer whitespace"
        )
    return key


def encode_value(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ClientPreferenceError("preference value must be valid JSON") from exc
    if len(encoded.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ClientPreferenceError(f"preference value exceeds {MAX_VALUE_BYTES} bytes")
    return encoded


def _decode_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _audit(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)


def _read_namespace(session, namespace: str) -> ClientPreferenceNamespace:
    rows = list(
        session.scalars(
            select(ClientPreferenceRow)
            .where(ClientPreferenceRow.namespace == namespace)
            .order_by(ClientPreferenceRow.key)
        )
    )
    values = {row.key: _decode_value(row.value) for row in rows}
    updated_at = max((row.updated_at for row in rows), default=None)
    return ClientPreferenceNamespace(namespace=namespace, values=values, updated_at=updated_at)


class ClientPreferenceService:
    def __init__(self, database: Database):
        self.database = database

    def get_namespace(self, namespace: str) -> ClientPreferenceNamespace:
        namespace = validate_namespace(namespace)
        with self.database.read() as session:
            return _read_namespace(session, namespace)

    def patch_namespace(
        self,
        namespace: str,
        values: dict[str, Any],
        *,
        who: str = "local",
        client: str = "service",
    ) -> ClientPreferenceNamespace:
        """Merge supplied key-value pairs into ``namespace``; an explicit ``None`` deletes that key."""
        namespace = validate_namespace(namespace)
        if not isinstance(values, dict):
            raise ClientPreferenceError("values must be a JSON object")
        prepared: dict[str, str | None] = {}
        for key, value in values.items():
            checked_key = validate_key(key)
            prepared[checked_key] = None if value is None else encode_value(value)
        now = now_utc()
        with self.database.transaction() as session:
            existing = {
                row.key: row
                for row in session.scalars(
                    select(ClientPreferenceRow).where(ClientPreferenceRow.namespace == namespace)
                )
            }
            projected_keys = set(existing)
            for key, encoded in prepared.items():
                if encoded is None:
                    projected_keys.discard(key)
                else:
                    projected_keys.add(key)
            if len(projected_keys) > MAX_KEYS_PER_NAMESPACE:
                raise ClientPreferenceError(f"namespace may hold at most {MAX_KEYS_PER_NAMESPACE} keys")
            for key, encoded in prepared.items():
                row = existing.get(key)
                if encoded is None:
                    if row is not None:
                        session.delete(row)
                elif row is None:
                    session.add(ClientPreferenceRow(namespace=namespace, key=key, value=encoded, updated_at=now))
                else:
                    row.value = encoded
                    row.updated_at = now
            _audit(
                session,
                "client_preferences.updated",
                who,
                client,
                {"namespace": namespace, "keys": sorted(prepared)},
            )
            session.flush()
            return _read_namespace(session, namespace)

    def put_namespace(
        self,
        namespace: str,
        values: dict[str, Any],
        *,
        who: str = "local",
        client: str = "service",
    ) -> ClientPreferenceNamespace:
        """Replace the entire key-value map of ``namespace``."""
        namespace = validate_namespace(namespace)
        if not isinstance(values, dict):
            raise ClientPreferenceError("values must be a JSON object")
        if len(values) > MAX_KEYS_PER_NAMESPACE:
            raise ClientPreferenceError(f"namespace may hold at most {MAX_KEYS_PER_NAMESPACE} keys")
        prepared: dict[str, str] = {}
        for key, value in values.items():
            checked_key = validate_key(key)
            prepared[checked_key] = encode_value(value)
        now = now_utc()
        with self.database.transaction() as session:
            existing = {
                row.key: row
                for row in session.scalars(
                    select(ClientPreferenceRow).where(ClientPreferenceRow.namespace == namespace)
                )
            }
            for key, row in existing.items():
                if key not in prepared:
                    session.delete(row)
            for key, encoded in prepared.items():
                current = existing.get(key)
                if current is None:
                    session.add(ClientPreferenceRow(namespace=namespace, key=key, value=encoded, updated_at=now))
                else:
                    current.value = encoded
                    current.updated_at = now
            _audit(
                session,
                "client_preferences.updated",
                who,
                client,
                {"namespace": namespace, "keys": sorted(prepared), "replaced": True},
            )
            session.flush()
            return _read_namespace(session, namespace)

    def delete_key(
        self,
        namespace: str,
        key: str,
        *,
        who: str = "local",
        client: str = "service",
    ) -> None:
        """Delete one key from ``namespace`` (idempotent when absent)."""
        namespace = validate_namespace(namespace)
        key = validate_key(key)
        with self.database.transaction() as session:
            row = session.get(ClientPreferenceRow, (namespace, key))
            if row is not None:
                session.delete(row)
                _audit(
                    session,
                    "client_preferences.deleted",
                    who,
                    client,
                    {"namespace": namespace, "key": key},
                )
