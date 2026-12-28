"""Static guardrails for the Web UI CSS tokens and stylesheets.

Checks every stylesheet under ``src/towaflow/web/`` for:
1. Balanced ``{`` / ``}`` braces (ignoring comments and quoted strings).
2. Undefined ``var(--...)`` references (when no fallback value is given).
3. Raw ``border-radius``, ``z-index``, and elevation ``box-shadow`` values outside ``tokens.css``.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "src" / "towaflow" / "web"
CSS_DIR = WEB_DIR / "css"

_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
_CUSTOM_PROP_DEF_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:")
_VAR_REF_RE = re.compile(r"var\(\s*(--[a-zA-Z0-9_-]+)(\s*,[^)]+)?\)")
_DECL_RE = re.compile(r"(?<![a-zA-Z0-9_-])(border-radius|z-index|box-shadow)\s*:\s*([^;{}]+)")
_RADIUS_TOKEN_RE = re.compile(r"^(?:0|50%|var\(--[a-zA-Z0-9_-]+(?:\s*,[^)]+)?\))$")
_Z_INDEX_ALLOWED_RE = re.compile(r"^(?:auto|var\(--z-[a-zA-Z0-9_-]+\))$")
_SHADOW_ALLOWED_RE = re.compile(
    r"^(?:none|var\(--shadow-[a-zA-Z0-9_-]+\)|inset\s+.+|0\s+0\s+0\s+3px\s+var\(--focus-[a-zA-Z0-9_-]+\))$"
)


def _strip_comments_preserve_lines(text: str) -> str:
    return _COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _check_braces(rel: str, cleaned: str) -> list[str]:
    stripped = _STRING_RE.sub('""', cleaned)
    depth = 0
    for idx, ch in enumerate(stripped):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return [f"{rel}:{_line_number(stripped, idx)}: unmatched closing brace '}}'"]
    if depth != 0:
        return [f"{rel}: unmatched opening brace '{{' (unclosed depth {depth})"]
    return []


def _split_top_level_tokens(value: str) -> list[str]:
    tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in value.strip():
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch.isspace() and depth == 0:
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def check_css_files(css_files: list[Path], *, root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    cleaned_by_file: dict[Path, str] = {}
    defined_vars: set[str] = set()

    for path in css_files:
        raw = path.read_text(encoding="utf-8")
        cleaned = _strip_comments_preserve_lines(raw)
        cleaned_by_file[path] = cleaned
        rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        errors.extend(_check_braces(rel, cleaned))
        defined_vars.update(_CUSTOM_PROP_DEF_RE.findall(cleaned))

    for path, cleaned in cleaned_by_file.items():
        rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        for match in _VAR_REF_RE.finditer(cleaned):
            name, fallback = match.group(1), match.group(2)
            if fallback is None and name not in defined_vars:
                line = _line_number(cleaned, match.start())
                errors.append(f"{rel}:{line}: undefined CSS custom property '{name}'")

        if path.name == "tokens.css":
            continue

        for match in _DECL_RE.finditer(cleaned):
            prop = match.group(1)
            value = " ".join(match.group(2).strip().split())
            line = _line_number(cleaned, match.start())
            if prop == "border-radius":
                parts = _split_top_level_tokens(value)
                if not parts or any(not _RADIUS_TOKEN_RE.match(part) for part in parts):
                    errors.append(
                        f"{rel}:{line}: raw border-radius '{value}'; use 0, 50%, or a radius token from tokens.css"
                    )
            elif prop == "z-index":
                if not _Z_INDEX_ALLOWED_RE.match(value):
                    errors.append(f"{rel}:{line}: raw z-index '{value}'; use a --z-* token from tokens.css")
            elif prop == "box-shadow" and not _SHADOW_ALLOWED_RE.match(value):
                errors.append(
                    f"{rel}:{line}: raw box-shadow '{value}'; use none, inset hairline, or a --shadow-* token"
                )

    return errors


def main() -> int:
    css_files = sorted(WEB_DIR.rglob("*.css"))
    errors = check_css_files(css_files)
    if errors:
        for err in errors:
            print(f"error: {err}", file=sys.stderr)
        return 1
    print("CSS checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
