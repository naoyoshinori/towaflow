"""Installation-wide defaults and system instructions."""

from __future__ import annotations

from .audit import record_audit

import json
from dataclasses import dataclass

from sqlalchemy import select

from ..infra.clock import now_utc
from ..infra.errors import DomainError
from ..database import Database
from ..database.tables import (
    AgentPresetRow,
    SystemSettingRow,
)

DEFAULT_MAX_CONCURRENT_RUNS = 4
ACP_POOL_HEADROOM = 2
DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC = 3600

DEFAULT_CLEAR_AGENT_ON_RETRY = True
DEFAULT_CLEAR_WORKFLOW_ON_RETRY = True

# (default, min_value, max_value)
RUNTIME_SETTINGS: dict[str, tuple[int, int, int]] = {
    "max_concurrent_runs": (DEFAULT_MAX_CONCURRENT_RUNS, 1, 10),
    "background_wait_timeout_sec": (DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC, 1, 86400),
}

RETRY_SETTINGS: dict[str, bool] = {
    "clear_agent_on_retry": DEFAULT_CLEAR_AGENT_ON_RETRY,
    "clear_workflow_on_retry": DEFAULT_CLEAR_WORKFLOW_ON_RETRY,
}


@dataclass(frozen=True)
class ReferenceSummary:
    name: str
    display_name: str | None
    status: str  # "ok" | "missing"

    def to_dict(self) -> dict:
        return {"name": self.name, "display_name": self.display_name, "status": self.status}


@dataclass(frozen=True)
class PresetReferenceSummary:
    id: int | None
    name: str
    status: str  # "ok" | "missing"

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "status": self.status}


def resolve_reference(session, model, target_id: int | None, snapshot: str | None) -> dict | None:
    """Resolve an Agent/Workflow reference to a structured ReferenceSummary dict without leaking internal IDs."""
    if target_id is None:
        if snapshot:
            return ReferenceSummary(name=snapshot, display_name=None, status="missing").to_dict()
        return None
    row = session.get(model, target_id)
    if row is not None:
        return ReferenceSummary(name=row.name, display_name=row.display_name, status="ok").to_dict()
    ident = snapshot or "unknown"
    return ReferenceSummary(name=ident, display_name=None, status="missing").to_dict()


def resolve_preset_reference(session, target_id: int | None, snapshot: str | None) -> dict | None:
    """Resolve an Agent Preset reference to a PresetReferenceSummary dict."""
    if target_id is None:
        if snapshot:
            return PresetReferenceSummary(id=None, name=snapshot, status="missing").to_dict()
        return None
    row = session.get(AgentPresetRow, target_id)
    if row is not None:
        return PresetReferenceSummary(id=row.id, name=row.name, status="ok").to_dict()
    return PresetReferenceSummary(id=target_id, name=snapshot or "unknown", status="missing").to_dict()


class SystemSettingsError(DomainError):
    """A system runtime setting is invalid."""


def read_system_runtime(session) -> dict[str, int]:
    """Read installation-wide runtime settings, filling defaults for unset keys."""
    values = {key: spec[0] for key, spec in RUNTIME_SETTINGS.items()}
    rows = session.execute(select(SystemSettingRow)).scalars()
    for row in rows:
        spec = RUNTIME_SETTINGS.get(row.key)
        if spec is None:
            continue
        try:
            parsed = json.loads(row.value)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, int) and not isinstance(parsed, bool):
            _default, minimum, maximum = spec
            if minimum <= parsed <= maximum:
                values[row.key] = parsed
    return values


def read_system_retry(session) -> dict[str, bool]:
    """Read installation-wide retry settings, filling defaults for unset or invalid keys."""
    values = dict(RETRY_SETTINGS)
    rows = session.execute(select(SystemSettingRow)).scalars()
    for row in rows:
        if row.key not in RETRY_SETTINGS:
            continue
        try:
            parsed = json.loads(row.value)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, bool):
            values[row.key] = parsed
    return values


def _audit(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)


class SystemSettingsService:
    def __init__(self, database: Database):
        self.database = database

    def get_runtime(self) -> dict[str, int]:
        """Installation-wide runtime settings."""
        with self.database.read() as session:
            return read_system_runtime(session)

    def set_runtime(
        self,
        values: dict[str, object],
        *,
        replace: bool = False,
        who: str = "local",
        client: str = "service",
    ) -> dict[str, int]:
        """Update installation-wide runtime settings (when replace=True, all keys are required)."""
        unknown = sorted(set(values) - set(RUNTIME_SETTINGS))
        if unknown:
            raise SystemSettingsError(f"unknown runtime setting: {', '.join(unknown)}")
        if replace:
            missing_keys = sorted(set(RUNTIME_SETTINGS) - set(values))
            if missing_keys:
                raise SystemSettingsError(f"missing runtime setting: {', '.join(missing_keys)}")
        if not values:
            raise SystemSettingsError("at least one runtime setting is required")
        validated: dict[str, int] = {}
        for key, raw in values.items():
            _default, minimum, maximum = RUNTIME_SETTINGS[key]
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise SystemSettingsError(f"{key} must be an integer")
            if not (minimum <= raw <= maximum):
                raise SystemSettingsError(f"{key} must be between {minimum} and {maximum}")
            validated[key] = raw
        now = now_utc()
        with self.database.transaction() as session:
            for key, number in validated.items():
                encoded = json.dumps(number)
                row = session.get(SystemSettingRow, key)
                if row is None:
                    session.add(SystemSettingRow(key=key, value=encoded, updated_at=now))
                else:
                    row.value = encoded
                    row.updated_at = now
            _audit(session, "system.runtime.updated", who, client, validated)
            session.flush()
            return read_system_runtime(session)

    def get_retry(self) -> dict[str, bool]:
        """Installation-wide retry policy settings."""
        with self.database.read() as session:
            return read_system_retry(session)

    def set_retry(
        self,
        values: dict[str, object],
        *,
        replace: bool = False,
        who: str = "local",
        client: str = "service",
    ) -> dict[str, bool]:
        """Update installation-wide retry policy settings (when replace=True, all keys are required)."""
        unknown = sorted(set(values) - set(RETRY_SETTINGS))
        if unknown:
            raise SystemSettingsError(f"unknown retry setting: {', '.join(unknown)}")
        if replace:
            missing_keys = sorted(set(RETRY_SETTINGS) - set(values))
            if missing_keys:
                raise SystemSettingsError(f"missing retry setting: {', '.join(missing_keys)}")
        if not values:
            raise SystemSettingsError("at least one retry setting is required")
        validated: dict[str, bool] = {}
        for key, raw in values.items():
            if not isinstance(raw, bool):
                raise SystemSettingsError(f"{key} must be a boolean")
            validated[key] = raw
        now = now_utc()
        with self.database.transaction() as session:
            for key, flag in validated.items():
                encoded = json.dumps(flag)
                row = session.get(SystemSettingRow, key)
                if row is None:
                    session.add(SystemSettingRow(key=key, value=encoded, updated_at=now))
                else:
                    row.value = encoded
                    row.updated_at = now
            _audit(session, "system.retry.updated", who, client, validated)
            session.flush()
            return read_system_retry(session)
