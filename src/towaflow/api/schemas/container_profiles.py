"""ContainerProfile API request and response schemas."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict

from ..params import NotNull, omittable


class ContainerProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    display_name: str
    service: str
    compose_yaml: str
    probe_result: dict[str, Any] | None = None


class ContainerProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Annotated[str, NotNull] = omittable()
    service: Annotated[str, NotNull] = omittable()
    compose_yaml: Annotated[str, NotNull] = omittable()
    probe_result: dict[str, Any] | None = None


class ContainerProfileResponse(BaseModel):
    name: str
    display_name: str
    service: str
    compose_yaml: str
    probe_result: dict[str, Any] | None = None
    version: int
    created_at: str
    updated_at: str


class ContainerProfileSummaryResponse(BaseModel):
    name: str
    display_name: str
    service: str
    version: int
    created_at: str
    updated_at: str


class ContainerProfileProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str
    compose_yaml: str


class ContainerProfileProbeResponse(BaseModel):
    ok: bool
    message: str | None = None
    warnings: list[str]
    result: dict[str, Any] | None = None
