"""Path parameter types shared by the route modules."""

from __future__ import annotations

from typing import Annotated

from fastapi import Path as ApiPath
from fastapi import Query
from pydantic import BeforeValidator, Field

# The allowed values of an enumerated input are defined once as Literal types in the service that enforces them;
# re-exporting them here keeps the API types, service validation, and OpenAPI schema derived from a single source.
from ..services.agent_tools import AgentType
from ..services.workflows import WorkflowType
from ..services.jobs import JobState
from ..services.tasks import TaskStatus

__all__ = [
    "IDENTIFIER_PATTERN",
    "AgentType",
    "DefinitionIdentifier",
    "JobState",
    "NotNull",
    "PositiveNumber",
    "QueryFlag",
    "TaskStatus",
    "WorkflowType",
    "WorkspaceName",
    "omittable",
]

IDENTIFIER_PATTERN = r"^(?:[a-z0-9]|[a-z0-9][a-z0-9-]{0,62}[a-z0-9])$"
WorkspaceName = Annotated[str, ApiPath(pattern=IDENTIFIER_PATTERN)]
DefinitionIdentifier = Annotated[str, ApiPath(pattern=IDENTIFIER_PATTERN)]
PositiveNumber = Annotated[int, ApiPath(ge=1)]


def _true_or_false(value: object) -> object:
    """A query string is text, so only the two spellings the API documents are read as a flag."""
    if value in ("true", "false"):
        return value == "true"
    raise ValueError("Input should be true or false")


# A flag in the query string: ``?pinned=true`` or ``?pinned=false``; 1, 0, yes, on, True and the like are refused.
# (A flag in a JSON body is ``StrictBool``: only the JSON values true and false.)
QueryFlag = Annotated[bool, BeforeValidator(_true_or_false), Query()]


# A field of a PATCH body can be left out (nothing changes), set to a value, or set to null. Null means something only
# for the fields written ``X | None`` in the update models (clear the value, follow the default, take the Job out of
# its Queue); every other field is typed ``Annotated[..., NotNull] = omittable()``: it may be left out, but an
# explicit null is a 400 that names the field. docs/design/web-api.md lists which is which.
def _not_null(value: object) -> object:
    if value is None:
        raise ValueError("must not be null")
    return value


def _without_default(schema: dict) -> None:
    schema.pop("default", None)


NotNull = BeforeValidator(_not_null)


def omittable():
    """The default of a PATCH field that may be left out; it is never used (the route dumps only what was sent)."""
    return Field(default=None, json_schema_extra=_without_default)
