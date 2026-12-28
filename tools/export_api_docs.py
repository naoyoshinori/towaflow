"""Export and validate the Web API v1 Markdown reference generated from OpenAPI + policy rules."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from towaflow.api.middleware import SESSION_EXCHANGE_PATH
from towaflow.api.policy import required

DEFAULT_OPENAPI = Path("docs/generated/openapi-v1.json")
DEFAULT_OUTPUT = Path("docs/generated/web-api-v1.md")

_METHODS = ("get", "post", "put", "patch", "delete")
_GENERIC_PREFIXES = ("PagedResponse_", "CursorResponse_", "StreamResponse_", "ListResponse_")


def _cell(value: object) -> str:
    text = " ".join(str(value).split())
    return text.replace("|", "\\|")


def _anchor(name: str) -> str:
    return re.sub(r"[^\w\s-]", "", name.strip().lower()).replace(" ", "-")


def _is_generic_wrapper(name: str) -> bool:
    return name.startswith(_GENERIC_PREFIXES)


def _format_ref(name: str, all_schemas: dict[str, dict], *, link: bool = True) -> str:
    if _is_generic_wrapper(name):
        prefix = name.split("_", 1)[0]
        wrapper = all_schemas.get(name, {})
        items_schema = wrapper.get("properties", {}).get("items", {}).get("items", {})
        inner = _format_type(items_schema, all_schemas, link=link)
        return f"`{prefix}[`{inner}`]`" if link else f"{prefix}[{inner}]"
    if link:
        return f"[`{name}`](#{_anchor(name)})"
    return name


def _format_type(schema: dict | None, all_schemas: dict[str, dict], *, link: bool = True) -> str:
    if not schema:
        return "`any`" if link else "any"
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return _format_ref(name, all_schemas, link=link)
    if "const" in schema:
        lit = json.dumps(schema["const"])
        return f"`{lit}`" if link else lit
    if "enum" in schema:
        parts = [json.dumps(v) for v in schema["enum"]]
        joined = " | ".join(parts)
        return f"`{joined}`" if link else joined
    for union_key in ("oneOf", "anyOf"):
        if union_key in schema:
            variants = schema[union_key]
            non_null = [v for v in variants if v.get("type") != "null"]
            has_null = len(non_null) < len(variants)
            formatted = [_format_type(v, all_schemas, link=link) for v in non_null]
            if has_null:
                formatted.append("`null`" if link else "null")
            return " | ".join(formatted)
    t = schema.get("type")
    if isinstance(t, list):
        formatted = [f"`{item}`" if link else str(item) for item in t]
        return " | ".join(formatted)
    if t == "array":
        inner = _format_type(schema.get("items"), all_schemas, link=link)
        return f"{inner}`[]`" if link else f"{inner}[]"
    if t == "object":
        addl = schema.get("additionalProperties")
        if isinstance(addl, dict):
            val = _format_type(addl, all_schemas, link=link)
            return f"`dict[str, `{val}`]`" if link else f"dict[str, {val}]"
        return "`object`" if link else "object"
    if t:
        return f"`{t}`" if link else str(t)
    return "`any`" if link else "any"


def _is_nullable(schema: dict) -> bool:
    for union_key in ("oneOf", "anyOf"):
        if union_key in schema:
            return any(v.get("type") == "null" for v in schema[union_key])
    t = schema.get("type")
    if isinstance(t, list):
        return "null" in t
    return t == "null"


def _permission_label(method: str, path: str) -> str:
    if path == SESSION_EXCHANGE_PATH:
        return "Public"
    sample_path = re.sub(r"\{[^}]+\}", "1", path)
    need = required(method.upper(), sample_path)
    return need if need is not None else "Authenticated"


def _request_label(op: dict, all_schemas: dict[str, dict]) -> str:
    body = op.get("requestBody")
    if not isinstance(body, dict):
        return ""
    content = body.get("content", {})
    if "application/json" in content:
        schema = content["application/json"].get("schema")
        return _format_type(schema, all_schemas, link=True)
    return ", ".join(f"`{ct}`" for ct in sorted(content))


def _response_summary(op: dict, all_schemas: dict[str, dict]) -> tuple[str, str, str]:
    responses = op.get("responses", {})
    success_codes = sorted(c for c in responses if c.startswith("2"))
    error_codes = sorted(c for c in responses if not c.startswith("2"))
    resp_label = ""
    for code in success_codes:
        content = responses[code].get("content", {})
        if "text/event-stream" in content:
            resp_label = "`text/event-stream`"
            break
        if "application/json" in content:
            schema = content["application/json"].get("schema")
            resp_label = _format_type(schema, all_schemas, link=True)
            break
    return resp_label, ", ".join(success_codes), ", ".join(error_codes)


def render_api_docs(document: dict) -> str:
    paths = document.get("paths", {})
    all_schemas: dict[str, dict] = document.get("components", {}).get("schemas", {})

    endpoints: list[tuple[str, str, dict]] = []
    sse_routes: list[tuple[str, dict]] = []
    for path in sorted(paths):
        ops = paths[path]
        for method in _METHODS:
            op = ops.get(method)
            if not isinstance(op, dict):
                continue
            endpoints.append((method, path, op))
            if "x-sse-events" in op:
                sse_routes.append((path, op["x-sse-events"]))

    named_schemas = sorted(name for name in all_schemas if not _is_generic_wrapper(name))

    lines = [
        "# Web API v1 Reference",
        "",
        "> **Document type:** Generated reference",
        "> **Source:** `docs/generated/openapi-v1.json` (from `src/towaflow/api/`) and `src/towaflow/api/policy.py`",
        "",
        "This file is generated by `tools/export_api_docs.py`; do not edit it by hand. Run "
        "`PYTHONPATH=src python3 tools/export_openapi.py && PYTHONPATH=src python3 tools/export_api_docs.py` "
        "after changing API routes or schemas. The design rules that cannot be expressed in OpenAPI alone are "
        "in [Web API & Realtime Events](../design/web-api.md).",
        "",
        f"The Web API v1 defines {len(endpoints)} HTTP endpoints and {len(named_schemas)} named schemas "
        "(see also the machine-readable [OpenAPI v1 document](openapi-v1.json) and "
        "[TypeScript definitions](api-v1.d.ts)).",
        "",
        "## Endpoint inventory",
        "",
        "| Method | Path | Operation ID | Permission | Request | Response | Success | Errors |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for method, path, op in endpoints:
        op_id = op.get("operationId", "")
        perm = _permission_label(method, path)
        req = _request_label(op, all_schemas)
        resp, ok_codes, err_codes = _response_summary(op, all_schemas)
        lines.append(
            f"| `{method.upper()}` | `{path}` | `{op_id}` | `{_cell(perm)}` | "
            f"{_cell(req)} | {_cell(resp)} | `{ok_codes}` | `{err_codes}` |"
        )

    if sse_routes:
        lines += ["", "## SSE event streams"]
        for path, events in sse_routes:
            lines += [
                "",
                f"### `GET {path}`",
                "",
                "| Event | Payload schema |",
                "| --- | --- |",
            ]
            for event_name, ref_obj in sorted(events.items()):
                payload = _format_type(ref_obj, all_schemas, link=True)
                lines.append(f"| `{event_name}` | {_cell(payload)} |")

    lines += [
        "",
        "## Collection envelopes",
        "",
        "| Envelope | Fields |",
        "| --- | --- |",
        (
            "| `PagedResponse[T]` | `items: T[]`, `total: integer`, `page: integer`, "
            "`page_size: integer`, `total_pages: integer` |"
        ),
        "| `CursorResponse[T]` | `items: T[]`, `page_info: {has_more: boolean, next_cursor: string \\| null}` |",
        "| `StreamResponse[T]` | `items: T[]`, `page_info: {has_more: boolean, next_after_id: integer \\| null}` |",
        "| `ListResponse[T]` | `items: T[]` |",
        "",
        "## Schema definitions",
    ]

    for name in named_schemas:
        schema = all_schemas[name]
        lines += ["", f"### `{name}`"]
        props = schema.get("properties")
        if isinstance(props, dict) and props:
            required_set = set(schema.get("required", ()))
            lines += [
                "",
                "| Field | Type | Required | Nullable |",
                "| --- | --- | --- | --- |",
            ]
            for field_name, field_schema in sorted(props.items()):
                ftype = _format_type(field_schema, all_schemas, link=True)
                req_str = "YES" if field_name in required_set else "NO"
                null_str = "YES" if _is_nullable(field_schema) else "NO"
                lines.append(f"| `{field_name}` | {_cell(ftype)} | {req_str} | {null_str} |")
        elif "oneOf" in schema or "anyOf" in schema:
            union_str = _format_type(schema, all_schemas, link=True)
            disc = schema.get("discriminator", {}).get("propertyName")
            if disc:
                lines += ["", f"Discriminated union on `{disc}`: {union_str}"]
            else:
                lines += ["", f"Union: {union_str}"]
        else:
            lines += ["", "Empty object (`{}`)."]

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"output path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--openapi",
        type=Path,
        default=DEFAULT_OPENAPI,
        help=f"input OpenAPI JSON path (default: {DEFAULT_OPENAPI})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify that the existing file matches the freshly generated reference without writing",
    )
    args = parser.parse_args()
    document = json.loads(args.openapi.read_text(encoding="utf-8"))
    rendered = render_api_docs(document)
    if args.check:
        if not args.output.is_file():
            print(f"error: {args.output} does not exist; run tools/export_api_docs.py", file=sys.stderr)
            return 1
        existing = args.output.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"error: {args.output} is out of date; run tools/export_api_docs.py", file=sys.stderr)
            return 1
        print(f"ok: {args.output} is up to date")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
