"""Generate TypeScript type declarations (docs/generated/api-v1.d.ts) from OpenAPI 3.1 using Python stdlib only."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_METHODS = ("get", "post", "put", "patch", "delete")


def _ts_ident(name: str) -> str:
    """Turn an OpenAPI schema name into a valid TypeScript identifier."""
    clean = re.sub(r"[^A-Za-z0-9_$]", "_", name)
    if not clean or clean[0].isdigit():
        clean = "_" + clean
    return clean


def _prop_name(name: str) -> str:
    return name if _IDENT_RE.fullmatch(name) else json.dumps(name)


def _schema_to_ts(schema: dict[str, Any] | None, *, indent: int = 0) -> str:
    if not schema or not isinstance(schema, dict):
        return "unknown"
    if "$ref" in schema:
        ref = schema["$ref"]
        return _ts_ident(ref.rsplit("/", 1)[-1])
    if "const" in schema:
        return json.dumps(schema["const"])
    if "enum" in schema:
        return " | ".join(json.dumps(v) for v in schema["enum"])
    if "anyOf" in schema:
        parts = [_schema_to_ts(sub, indent=indent) for sub in schema["anyOf"]]
        return " | ".join(dict.fromkeys(parts))
    if "oneOf" in schema:
        parts = [_schema_to_ts(sub, indent=indent) for sub in schema["oneOf"]]
        return " | ".join(dict.fromkeys(parts))
    if "allOf" in schema:
        parts = [_schema_to_ts(sub, indent=indent) for sub in schema["allOf"]]
        return " & ".join(parts)

    kind = schema.get("type")
    if isinstance(kind, list):
        parts = [_schema_to_ts({**schema, "type": item}, indent=indent) for item in kind]
        return " | ".join(dict.fromkeys(parts))
    if kind == "null":
        return "null"
    if kind == "boolean":
        return "boolean"
    if kind in ("integer", "number"):
        return "number"
    if kind == "string":
        return "string"
    if kind == "array":
        item_ts = _schema_to_ts(schema.get("items"), indent=indent)
        if " | " in item_ts or " & " in item_ts:
            return f"({item_ts})[]"
        return f"{item_ts}[]"
    if kind == "object" or "properties" in schema or "additionalProperties" in schema:
        props = schema.get("properties")
        addl = schema.get("additionalProperties")
        if props:
            required = set(schema.get("required") or [])
            pad = "  " * (indent + 1)
            close_pad = "  " * indent
            lines = ["{"]
            for key, sub in props.items():
                opt = "" if key in required else "?"
                lines.append(f"{pad}{_prop_name(key)}{opt}: {_schema_to_ts(sub, indent=indent + 1)};")
            if isinstance(addl, dict):
                lines.append(f"{pad}[key: string]: {_schema_to_ts(addl, indent=indent + 1)};")
            lines.append(f"{close_pad}}}")
            return "\n".join(lines)
        if isinstance(addl, dict):
            return f"Record<string, {_schema_to_ts(addl, indent=indent)}>"
        return "Record<string, unknown>"
    return "unknown"


def render_typescript(document: dict[str, Any]) -> str:
    """Render TypeScript interfaces and operation maps from an OpenAPI 3.1 dict."""
    lines: list[str] = [
        "/* eslint-disable */",
        "// Auto-generated from docs/generated/openapi-v1.json by tools/generate_ts_types.py.",
        "// Do not edit manually; run `python3 tools/generate_ts_types.py` to regenerate.",
        "",
    ]

    schemas = document.get("components", {}).get("schemas", {})
    for name in sorted(schemas):
        schema = schemas[name]
        ts_name = _ts_ident(name)
        if (
            schema.get("type") == "object"
            and schema.get("properties")
            and not any(k in schema for k in ("anyOf", "oneOf", "allOf", "enum"))
        ):
            required = set(schema.get("required") or [])
            lines.append(f"export interface {ts_name} {{")
            for prop, sub in schema["properties"].items():
                opt = "" if prop in required else "?"
                lines.append(f"  {_prop_name(prop)}{opt}: {_schema_to_ts(sub, indent=1)};")
            addl = schema.get("additionalProperties")
            if isinstance(addl, dict):
                lines.append(f"  [key: string]: {_schema_to_ts(addl, indent=1)};")
            lines.append("}")
        else:
            lines.append(f"export type {ts_name} = {_schema_to_ts(schema, indent=0)};")
        lines.append("")

    # Operation map keyed by operationId
    lines.append("export interface ApiOperations {")
    ops: list[tuple[str, str, str, dict[str, Any]]] = []
    for path, methods in sorted(document.get("paths", {}).items()):
        for method in _METHODS:
            op = methods.get(method)
            if isinstance(op, dict) and isinstance(op.get("operationId"), str):
                ops.append((op["operationId"], method.upper(), path, op))
    for op_id, method, path, op in sorted(ops):
        req_ts = "never"
        req_content = (op.get("requestBody") or {}).get("content", {})
        if "application/json" in req_content:
            req_ts = _schema_to_ts(req_content["application/json"].get("schema"), indent=2)
        resp_ts = "void"
        for code, resp in sorted((op.get("responses") or {}).items()):
            if not code.startswith("2"):
                continue
            if code == "204":
                resp_ts = "void"
                break
            content = resp.get("content", {})
            if "application/json" in content:
                resp_ts = _schema_to_ts(content["application/json"].get("schema"), indent=2)
                break
            if "text/event-stream" in content:
                resp_ts = "EventSource"
                break
        lines.append(f"  {_prop_name(op_id)}: {{")
        lines.append(f"    method: {json.dumps(method)};")
        lines.append(f"    path: {json.dumps(path)};")
        lines.append(f"    request: {req_ts};")
        lines.append(f"    response: {resp_ts};")
        lines.append("  };")
    lines.append("}")
    lines.append("")

    # SSE event maps keyed by stream path
    lines.append("export interface SseEventStreams {")
    for path, methods in sorted(document.get("paths", {}).items()):
        op = methods.get("get")
        if not isinstance(op, dict) or "x-sse-events" not in op:
            continue
        lines.append(f"  {json.dumps(path)}: {{")
        for event_name, event_schema in sorted(op["x-sse-events"].items()):
            lines.append(f"    {_prop_name(event_name)}: {_schema_to_ts(event_schema, indent=2)};")
        lines.append("  };")
    lines.append("}")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("docs/generated/openapi-v1.json"),
        help="OpenAPI JSON path (default: docs/generated/openapi-v1.json)",
    )
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=Path("docs/generated/api-v1.d.ts"),
        help="output declaration path (default: docs/generated/api-v1.d.ts)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify that the existing declaration file matches the OpenAPI document without writing",
    )
    args = parser.parse_args()
    document = json.loads(args.input.read_text(encoding="utf-8"))
    rendered = render_typescript(document)
    if args.check:
        if not args.output.is_file():
            print(f"error: {args.output} does not exist; run tools/generate_ts_types.py", file=sys.stderr)
            return 1
        existing = args.output.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"error: {args.output} is out of date; run tools/generate_ts_types.py", file=sys.stderr)
            return 1
        print(f"ok: {args.output} is up to date")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
