#!/usr/bin/env python3
"""Static dead-code guard for TowaFlow (CSS tokens/classes, JS top-level defs, Python top-level defs).

Run via `python tools/check_dead_code.py` (invoked automatically by `tools/check.sh` and CI).
Uses only the Python standard library so it requires no extra dependencies.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "src" / "towaflow" / "web"
CSS_DIR = WEB_DIR / "css"
PY_SRC_DIR = ROOT / "src" / "towaflow"

# CSS classes assembled dynamically in JS (e.g. `s-${status}`, `tool-${status}`, `${name}-collapsed`)
# or emitted by vendored renderers (highlight.js, mermaid).
DYNAMIC_CSS_PREFIXES = ("s-", "tool-", "hljs", "mermaid")
DYNAMIC_CSS_CLASSES = frozenset({"left-collapsed", "right-collapsed"})

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_CSS_VAR_DEF_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:")
_CSS_CLASS_RE = re.compile(r"(?<![0-9a-zA-Z_-])\.([a-zA-Z][a-zA-Z0-9_-]*)")
_JS_TOP_DECL_RE = re.compile(r"^(?:export\s+)?(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z0-9_$]+)", re.M)


def _read_texts(paths: list[Path]) -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8", errors="ignore") for p in paths}


def _web_sources() -> tuple[list[Path], list[Path], list[Path]]:
    js_files = sorted(p for p in WEB_DIR.rglob("*.js") if "vendor" not in p.parts)
    html_files = sorted(p for p in WEB_DIR.rglob("*.html") if "vendor" not in p.parts)
    css_files = sorted(CSS_DIR.glob("*.css"))
    return js_files, html_files, css_files


def _check_css(
    css_texts: dict[Path, str],
    web_combined: str,
) -> list[str]:
    issues: list[str] = []
    css_combined = "\n".join(css_texts.values())

    # 1. Unused CSS custom properties (--*)
    seen_vars: dict[str, tuple[Path, int]] = {}
    for path, text in css_texts.items():
        for match in _CSS_VAR_DEF_RE.finditer(text):
            var_name = match.group(1)
            if var_name not in seen_vars:
                seen_vars[var_name] = (path, text[: match.start()].count("\n") + 1)

    for var_name, (path, line) in sorted(seen_vars.items()):
        in_css = re.search(r"var\(\s*" + re.escape(var_name) + r"\b", css_combined)
        in_web = re.search(re.escape(var_name) + r"\b", web_combined)
        if not in_css and not in_web:
            rel = path.relative_to(ROOT)
            issues.append(f"{rel}:{line}: unused CSS custom property {var_name}")

    # 2. Unused CSS classes
    seen_classes: dict[str, tuple[Path, int]] = {}
    for path, raw_text in css_texts.items():
        # Replace comments with same-length newlines so line numbers stay exact.
        stripped = _CSS_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), raw_text)
        for match in _CSS_CLASS_RE.finditer(stripped):
            cls = match.group(1)
            if cls not in seen_classes:
                seen_classes[cls] = (path, stripped[: match.start()].count("\n") + 1)

    for cls, (path, line) in sorted(seen_classes.items()):
        if cls in DYNAMIC_CSS_CLASSES or cls.startswith(DYNAMIC_CSS_PREFIXES):
            continue
        pat = r"(?<![a-zA-Z0-9_-])" + re.escape(cls) + r"(?![a-zA-Z0-9_-])"
        if not re.search(pat, web_combined):
            rel = path.relative_to(ROOT)
            issues.append(f"{rel}:{line}: unused CSS class .{cls}")

    return issues


def _check_js(js_texts: dict[Path, str], html_texts: dict[Path, str], test_text: str) -> list[str]:
    issues: list[str] = []
    all_web = {**js_texts, **html_texts}

    for path, text in js_texts.items():
        for match in _JS_TOP_DECL_RE.finditer(text):
            name = match.group(1)
            if len(name) <= 2:
                continue
            pat = re.compile(r"\b" + re.escape(name) + r"\b")
            if len(pat.findall(text)) > 1:
                continue
            if any(pat.search(other) for other_path, other in all_web.items() if other_path != path):
                continue
            if pat.search(test_text):
                continue
            line = text[: match.start()].count("\n") + 1
            rel = path.relative_to(ROOT)
            issues.append(f"{rel}:{line}: unused JS symbol {name}")

    return issues


def _check_python(py_texts: dict[Path, str], extra_text: str) -> list[str]:
    issues: list[str] = []

    for path, text in py_texts.items():
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = node.name
            if name.startswith("__") and name.endswith("__"):
                continue
            if node.decorator_list:
                continue
            pat = re.compile(r"\b" + re.escape(name) + r"\b")
            if len(pat.findall(text)) > 1:
                continue
            if any(pat.search(other) for other_path, other in py_texts.items() if other_path != path):
                continue
            if pat.search(extra_text):
                continue
            rel = path.relative_to(ROOT)
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            issues.append(f"{rel}:{node.lineno}: unused Python {kind} {name}")

    return issues


def main() -> int:
    js_files, html_files, css_files = _web_sources()
    js_texts = _read_texts(js_files)
    html_texts = _read_texts(html_files)
    css_texts = _read_texts(css_files)
    web_combined = "\n".join([*js_texts.values(), *html_texts.values()])

    test_files = sorted(p for p in (ROOT / "tests").rglob("*") if p.is_file() and p.suffix in (".py", ".js", ".mjs"))
    test_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in test_files)

    py_files = sorted(PY_SRC_DIR.rglob("*.py"))
    py_texts = _read_texts(py_files)
    tools_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in (ROOT / "tools").rglob("*.py"))

    issues = [
        *_check_css(css_texts, web_combined),
        *_check_js(js_texts, html_texts, test_text),
        *_check_python(py_texts, test_text + "\n" + tools_text),
    ]

    if issues:
        for issue in issues:
            print(issue, file=sys.stderr)
        print(f"Dead code check failed ({len(issues)} issue(s)).", file=sys.stderr)
        return 1

    print("Dead code checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
