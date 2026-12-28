"""Global ContainerProfile catalog service (Docker Compose definitions for isolated ACP Agents)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..database import Database
from ..database.tables import ContainerProfileRow
from ..execution.compose_runtime import ComposeValidationError, validate_compose_yaml
from ..infra.clock import now_utc
from ..infra.errors import DomainError, NotFoundError
from ..infra.identifiers import InvalidIdentifier, validate_identifier
from ..infra.paging import DEFAULT_PAGE_SIZE, Page, slice_page
from ..infra.redaction import redact_value
from ..infra.text_limits import MAX_TEXT_CHARS
from ..infra.validation import FieldError, Validation, ValidationFailed
from ..infra.versioning import ExpectedVersion, check_expected_version
from .audit import record_audit
from .query_helpers import contains, ordering

CONTAINER_PROFILE_SORTS = ("display_name", "name", "service", "updated_at", "created_at")

_UNSET = object()

ContainerProfileProbePort = Callable[[str, str], dict[str, Any]]


class ContainerProfileError(DomainError):
    """Invalid Container Profile input or state."""


class ContainerProfileNotFound(NotFoundError):
    """Container Profile was not found."""


@dataclass(frozen=True)
class ContainerProfile:
    id: int
    name: str
    display_name: str
    service: str
    compose_yaml: str
    probe_result: dict[str, Any] | None
    version: int
    created_at: str
    updated_at: str

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "service": self.service,
            "compose_yaml": self.compose_yaml,
            "probe_result": self.probe_result,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "service": self.service,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _view(row: ContainerProfileRow) -> ContainerProfile:
    return ContainerProfile(
        id=row.id,
        name=row.name,
        display_name=row.display_name,
        service=row.service,
        compose_yaml=row.compose_yaml,
        probe_result=row.probe_result_dict(),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _serialize_probe_result(probe_result: dict[str, Any] | None) -> str | None:
    if probe_result is None:
        return None
    if not isinstance(probe_result, dict):
        raise ContainerProfileError("probe_result must be an object or null")
    encoded = json.dumps(redact_value(probe_result), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(encoded) > MAX_TEXT_CHARS:
        raise ContainerProfileError("probe_result is too large")
    return encoded


class ContainerProfileService:
    """CRUD, validation, optimistic concurrency, audit logging, and probe delegation for Container Profiles."""

    def __init__(
        self,
        database: Database,
        *,
        probe_port: ContainerProfileProbePort | None = None,
        towaflow_home: Path | None = None,
    ) -> None:
        self.database = database
        self._probe_port = probe_port
        self._towaflow_home = towaflow_home

    def _validate_fields(
        self,
        problems: Validation,
        *,
        display_name: str,
        service: str,
        compose_yaml: str,
    ) -> tuple[str, str]:
        cleaned_display = display_name.strip()
        if not cleaned_display:
            problems.add("display_name", "display name must not be empty")
        elif len(cleaned_display) > 200:
            problems.add("display_name", "display name must be at most 200 characters")

        cleaned_service = service.strip()
        if not cleaned_service:
            problems.add("service", "service must not be empty")
        elif len(cleaned_service) > 128 or "\x00" in cleaned_service:
            problems.add("service", "service must be a valid Compose service name")

        if not problems.failed("service"):
            try:
                validate_compose_yaml(compose_yaml, cleaned_service, towaflow_home=self._towaflow_home)
            except ComposeValidationError as exc:
                problems.add("compose_yaml", str(exc))

        return cleaned_display, cleaned_service

    def create(
        self,
        *,
        name: str,
        display_name: str,
        service: str,
        compose_yaml: str,
        probe_result: dict[str, Any] | None = None,
        who: str = "local",
        client: str = "service",
    ) -> ContainerProfile:
        problems = Validation()
        try:
            validate_identifier(name, field="container profile name")
        except InvalidIdentifier as exc:
            problems.add("name", str(exc))
        cleaned_display, cleaned_service = self._validate_fields(
            problems, display_name=display_name, service=service, compose_yaml=compose_yaml
        )
        serialized_probe: str | None = None
        try:
            serialized_probe = _serialize_probe_result(probe_result)
        except ContainerProfileError as exc:
            problems.add("probe_result", str(exc))

        try:
            with self.database.transaction() as session:
                if (
                    not problems.failed("name")
                    and session.scalar(select(ContainerProfileRow.id).where(ContainerProfileRow.name == name))
                    is not None
                ):
                    problems.conflict("name", f"container profile already exists: {name}")
                problems.raise_if_any()
                now = now_utc()
                row = ContainerProfileRow(
                    name=name,
                    display_name=cleaned_display,
                    service=cleaned_service,
                    compose_yaml=compose_yaml,
                    probe_result=serialized_probe,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
                session.flush()
                created = _view(row)
                record_audit(
                    session,
                    "container_profile.created",
                    who,
                    client,
                    {"id": row.id, "name": row.name, "display_name": row.display_name, "service": row.service},
                )
                return created
        except IntegrityError as exc:
            raise ValidationFailed(
                [FieldError("name", f"container profile already exists: {name}")], conflict=True
            ) from exc

    def get(self, name: str) -> ContainerProfile:
        validate_identifier(name, field="container profile name")
        with self.database.read() as session:
            row = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == name))
            if row is None:
                raise ContainerProfileNotFound(f"container profile not found: {name}")
            return _view(row)

    def list(self) -> list[ContainerProfile]:
        with self.database.read() as session:
            rows = list(
                session.scalars(
                    select(ContainerProfileRow).order_by(
                        func.lower(ContainerProfileRow.display_name), ContainerProfileRow.name
                    )
                )
            )
            return [_view(row) for row in rows]

    def page(
        self,
        *,
        q: str | None = None,
        search_yaml: bool = False,
        sort: str = "display_name",
        order: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page:
        if sort not in CONTAINER_PROFILE_SORTS:
            raise ContainerProfileError(f"sort must be one of: {', '.join(CONTAINER_PROFILE_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise ContainerProfileError("order must be asc or desc")
        spec = {
            "display_name": (func.lower(ContainerProfileRow.display_name), ContainerProfileRow.name, "asc"),
            "name": (func.lower(ContainerProfileRow.name), ContainerProfileRow.name, "asc"),
            "service": (func.lower(ContainerProfileRow.service), ContainerProfileRow.name, "asc"),
            "updated_at": (ContainerProfileRow.updated_at, ContainerProfileRow.name, "desc"),
            "created_at": (ContainerProfileRow.created_at, ContainerProfileRow.name, "desc"),
        }
        statement = select(ContainerProfileRow).order_by(*ordering(sort, order, spec))
        columns = (
            (
                ContainerProfileRow.name,
                ContainerProfileRow.display_name,
                ContainerProfileRow.service,
                ContainerProfileRow.compose_yaml,
            )
            if search_yaml
            else (
                ContainerProfileRow.name,
                ContainerProfileRow.display_name,
                ContainerProfileRow.service,
            )
        )
        search = contains(q, *columns)
        if search is not None:
            statement = statement.where(search)
        with self.database.read() as session:
            rows = [_view(row) for row in session.scalars(statement)]
            return slice_page(rows, page, page_size)

    def update(
        self,
        name: str,
        *,
        display_name: str | None = None,
        service: str | None = None,
        compose_yaml: str | None = None,
        probe_result: dict[str, Any] | None | object = _UNSET,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> ContainerProfile:
        validate_identifier(name, field="container profile name")
        with self.database.transaction() as session:
            row = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == name))
            if row is None:
                raise ContainerProfileNotFound(f"container profile not found: {name}")
            check_expected_version(expected_version, row.version)
            next_display = row.display_name if display_name is None else display_name
            next_service = row.service if service is None else service
            next_yaml = row.compose_yaml if compose_yaml is None else compose_yaml

            problems = Validation()
            cleaned_display, cleaned_service = self._validate_fields(
                problems, display_name=next_display, service=next_service, compose_yaml=next_yaml
            )
            serialized_probe = row.probe_result
            if probe_result is not _UNSET:
                try:
                    serialized_probe = _serialize_probe_result(
                        probe_result if isinstance(probe_result, dict) or probe_result is None else None
                    )
                except ContainerProfileError as exc:
                    problems.add("probe_result", str(exc))
            problems.raise_if_any()

            row.display_name = cleaned_display
            row.service = cleaned_service
            row.compose_yaml = next_yaml
            row.probe_result = serialized_probe
            row.updated_at = now_utc()
            row.version = (row.version or 1) + 1
            session.flush()
            updated = _view(row)
            record_audit(
                session,
                "container_profile.updated",
                who,
                client,
                {
                    "id": row.id,
                    "name": row.name,
                    "display_name": row.display_name,
                    "service": row.service,
                    "version": row.version,
                },
            )
            return updated

    def delete(
        self,
        name: str,
        *,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> None:
        validate_identifier(name, field="container profile name")
        with self.database.transaction() as session:
            row = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == name))
            if row is None:
                raise ContainerProfileNotFound(f"container profile not found: {name}")
            check_expected_version(expected_version, row.version)
            detail = {"id": row.id, "name": row.name, "display_name": row.display_name, "service": row.service}
            session.delete(row)
            session.flush()
            record_audit(session, "container_profile.deleted", who, client, detail)

    def probe(self, compose_yaml: str, service: str) -> dict[str, Any]:
        if self._probe_port is None:
            return {
                "ok": False,
                "message": "container profile probe is not configured",
                "warnings": [],
                "result": None,
            }
        return self._probe_port(compose_yaml, service)
