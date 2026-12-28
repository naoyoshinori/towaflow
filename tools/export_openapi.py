"""Export and validate the canonical TowaFlow Web API v1 OpenAPI 3.1 document."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

from towaflow.app import create_app
from towaflow.initialize import initialize_home

_METHODS = {"get", "post", "put", "patch", "delete"}
_CAMEL_RE = re.compile(r"^[a-z][a-zA-Z0-9]+$")


def validate_openapi(document: dict) -> list[str]:
    """Verify 100% typed non-204 JSON responses and unique camelCase operationIds."""
    errors: list[str] = []
    seen_ids: set[str] = set()
    for path, methods in document.get("paths", {}).items():
        for method, op in methods.items():
            if method not in _METHODS or not isinstance(op, dict):
                continue
            op_id = op.get("operationId")
            if not isinstance(op_id, str) or not _CAMEL_RE.fullmatch(op_id):
                errors.append(f"invalid or missing camelCase operationId on {method.upper()} {path}: {op_id!r}")
            elif op_id in seen_ids:
                errors.append(f"duplicate operationId {op_id!r} on {method.upper()} {path}")
            else:
                seen_ids.add(op_id)
            for code, resp in op.get("responses", {}).items():
                if not code.startswith("2") or code == "204":
                    continue
                content = resp.get("content", {})
                if "application/json" in content:
                    schema = content["application/json"].get("schema")
                    if not schema or schema == {}:
                        errors.append(f"untyped JSON response schema on {method.upper()} {path} ({code})")
    return errors


def build_openapi() -> dict:
    """Create a disposable home and build the deterministic OpenAPI document."""
    with tempfile.TemporaryDirectory(prefix="towaflow-openapi-") as directory:
        home = Path(directory)
        initialize_home(home)
        app = create_app(
            home=home,
            environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "openapi-export"},
        )
        try:
            document = app.openapi()
        finally:
            app.state.database.close()
    problems = validate_openapi(document)
    if problems:
        raise RuntimeError("OpenAPI contract validation failed:\n  - " + "\n  - ".join(problems))
    return document


def render_openapi() -> str:
    return json.dumps(build_openapi(), indent=2, sort_keys=True) + "\n"


def export_openapi(output: Path) -> None:
    text = render_openapi()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=Path("docs/generated/openapi-v1.json"),
        help="output path (default: docs/generated/openapi-v1.json)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify that the existing file matches the freshly exported OpenAPI document without writing",
    )
    args = parser.parse_args()
    rendered = render_openapi()
    if args.check:
        if not args.output.is_file():
            print(f"error: {args.output} does not exist; run tools/export_openapi.py", file=sys.stderr)
            return 1
        existing = args.output.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"error: {args.output} is out of date; run tools/export_openapi.py", file=sys.stderr)
            return 1
        print(f"ok: {args.output} is up to date")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
