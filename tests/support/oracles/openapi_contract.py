"""Runtime OpenAPI 3.1 response and SSE event validator for test clients."""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

_DOC_URI = "urn:towaflow:openapi-v1"
_SPEC_PATH = Path(__file__).resolve().parents[3] / "docs" / "generated" / "openapi-v1.json"
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head"})
_PARAM_RE = re.compile(r"\{[^/]+\}")
_ETAG_RE = re.compile(r'^(?:W/)?"v\d+"$')


def _escape_pointer(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _compile_path_pattern(template: str) -> tuple[tuple[int, int, int, str], re.Pattern[str]]:
    parts = [part for part in template.split("/") if part]
    param_count = 0
    literal_chars = 0
    regex_parts: list[str] = []
    for part in parts:
        if _PARAM_RE.fullmatch(part):
            param_count += 1
            regex_parts.append(r"[^/]+")
        else:
            literal_chars += len(part)
            regex_parts.append(re.escape(part))
    pattern = re.compile("^/" + "/".join(regex_parts) + "$")
    sort_key = (param_count, -literal_chars, -len(parts), template)
    return sort_key, pattern


@functools.lru_cache(maxsize=1)
def _contract() -> tuple[dict[str, Any], Registry, tuple[tuple[re.Pattern[str], str, dict[str, Any]], ...]]:
    document = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
    resource = Resource.from_contents(document, default_specification=DRAFT202012)
    registry = Registry().with_resource(_DOC_URI, resource)
    routes: list[tuple[tuple[int, int, int, str], re.Pattern[str], str, dict[str, Any]]] = []
    for template, operations in document.get("paths", {}).items():
        if not isinstance(operations, dict):
            continue
        sort_key, pattern = _compile_path_pattern(template)
        routes.append((sort_key, pattern, template, operations))
    routes.sort(key=lambda item: item[0])
    compiled = tuple((pattern, template, operations) for _, pattern, template, operations in routes)
    return document, registry, compiled


@functools.lru_cache(maxsize=512)
def _validator_for(pointer: str) -> Draft202012Validator:
    _, registry, _ = _contract()
    return Draft202012Validator({"$ref": f"{_DOC_URI}#{pointer}"}, registry=registry)


def _match_operation(method: str, clean_path: str) -> tuple[str, dict[str, Any]] | None:
    _, _, routes = _contract()
    lower_method = method.lower()
    for pattern, template, operations in routes:
        if pattern.fullmatch(clean_path) and lower_method in operations and lower_method in _HTTP_METHODS:
            return template, operations[lower_method]
    return None


def _match_sse_operation(clean_path: str) -> tuple[str, dict[str, Any]] | None:
    _, _, routes = _contract()
    for pattern, template, operations in routes:
        if pattern.fullmatch(clean_path) and "get" in operations:
            return template, operations["get"]
    return None


def _is_json_headers(headers: Any) -> bool:
    if headers is None:
        return True
    content_type = headers.get("Content-Type") or headers.get("content-type") or ""
    if not content_type:
        return True
    return "application/json" in content_type.lower()


def validate_response(method: str, full_path: str, status: int, headers: Any, data: Any) -> None:
    """Validate an HTTP response from Web API v1 against docs/generated/openapi-v1.json."""
    clean_path = full_path.split("?", 1)[0]
    if method.upper() == "OPTIONS" or not clean_path.startswith("/api/v1/") or clean_path == "/api/v1/openapi.json":
        return

    matched = _match_operation(method, clean_path)
    if matched is None:
        # Unmatched 4xx/5xx from middleware/errors must still follow ErrorResponse when returning error objects.
        if status >= 400 and _is_json_headers(headers) and isinstance(data, dict) and "error" in data:
            try:
                _validator_for("/components/schemas/ErrorResponse").validate(data)
            except ValidationError as exc:
                raise AssertionError(
                    f"OpenAPI ErrorResponse violation on unmatched {method.upper()} {full_path} ({status}): "
                    f"{exc.message}"
                ) from exc
        return

    template, operation = matched
    responses = operation.get("responses", {})
    status_key = str(status)
    if status_key not in responses:
        documented = ", ".join(sorted(responses))
        raise AssertionError(
            f"Undocumented status {status} for {method.upper()} {full_path} ({template}); documented: [{documented}]"
        )

    if headers is not None:
        etag = headers.get("ETag") or headers.get("etag")
        if etag is not None and not _ETAG_RE.fullmatch(etag):
            raise AssertionError(
                f"Invalid ETag header {etag!r} for {method.upper()} {full_path} ({status}) [{template}]"
            )
        replayed = headers.get("Idempotency-Replayed") or headers.get("idempotency-replayed")
        if replayed is not None and replayed != "true":
            raise AssertionError(
                f"Invalid Idempotency-Replayed header {replayed!r} for {method.upper()} {full_path} ({status})"
            )

    if status == 204:
        if data is not None:
            raise AssertionError(
                f"Expected empty body for 204 response on {method.upper()} {full_path} ({template}), got {data!r}"
            )
        return

    content = responses[status_key].get("content", {})
    if "application/json" not in content or "schema" not in content["application/json"]:
        return
    if not _is_json_headers(headers):
        return

    pointer = (
        f"/paths/{_escape_pointer(template)}/{method.lower()}/responses/{status_key}/content/application~1json/schema"
    )
    try:
        _validator_for(pointer).validate(data)
    except ValidationError as exc:
        raise AssertionError(
            f"OpenAPI response schema violation on {method.upper()} {full_path} ({status}) [{template}]: {exc.message}"
        ) from exc


def validate_sse_event(full_path: str, event_name: str, data: Any) -> None:
    """Validate an SSE event frame against x-sse-events in docs/generated/openapi-v1.json."""
    clean_path = full_path.split("?", 1)[0]
    matched = _match_sse_operation(clean_path)
    if matched is None:
        raise AssertionError(f"No OpenAPI GET operation matches SSE path {full_path!r}")
    template, operation = matched
    sse_events = operation.get("x-sse-events")
    if not isinstance(sse_events, dict) or event_name not in sse_events:
        documented = ", ".join(sorted(sse_events)) if isinstance(sse_events, dict) else ""
        raise AssertionError(
            f"Undocumented SSE event {event_name!r} for {full_path} ({template}); documented: [{documented}]"
        )
    ref = sse_events[event_name].get("$ref", "")
    if not ref.startswith("#/"):
        raise AssertionError(f"Unsupported SSE schema ref {ref!r} for {template} event {event_name!r}")
    pointer = ref[1:]
    try:
        _validator_for(pointer).validate(data)
    except ValidationError as exc:
        raise AssertionError(
            f"OpenAPI SSE schema violation on {full_path} event {event_name!r} [{template}]: {exc.message}"
        ) from exc
