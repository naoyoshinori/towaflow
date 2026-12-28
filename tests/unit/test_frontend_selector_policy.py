"""AST-based selector policy guard for frontend browser tests (docs/design/testing.md).

Enforces across all `tests/scenarios/frontend/test_*.py` files:
1. No `locator('[data-testid=...]')` CSS attribute selectors (use `get_by_test_id(...)` instead).
2. No CSS class (`.foo`) or CSS ID (`#bar`) selectors.
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

import pytest

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]

FRONTEND_DIR = Path(__file__).resolve().parents[1] / "scenarios" / "frontend"

ATTR_BLOCK_RE = re.compile(r"\[[^\]]*\]")
CLASS_TOKEN_RE = re.compile(r"\.[a-zA-Z_-][a-zA-Z0-9_-]*")
ID_TOKEN_RE = re.compile(r"#[a-zA-Z_-][a-zA-Z0-9_-]*")
TESTID_ATTR_RE = re.compile(r"\[\s*data-testid\b")


def _extract_selector_text(node: ast.AST) -> str | None:
    """Extract a static or partially interpolated CSS selector string from an AST node.

    Handles string literals, f-strings (`ast.JoinedStr`), and recursive string
    concatenation (`ast.BinOp` with `ast.Add` only). Non-string operands within
    string concatenations or f-strings are represented as `__EXPR__` so adjacent
    selector tokens remain detectable.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("__EXPR__")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _extract_selector_text(node.left)
        right = _extract_selector_text(node.right)
        if left is None and right is None:
            return None
        return (left if left is not None else "__EXPR__") + (right if right is not None else "__EXPR__")
    return None


def _scan_source(
    source: str, filename: str = "<memory>"
) -> tuple[list[tuple[int, str]], list[tuple[int, str]], list[tuple[int, str]]]:
    tree = ast.parse(source, filename=filename)
    class_hits: list[tuple[int, str]] = []
    id_hits: list[tuple[int, str]] = []
    testid_attr_hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "locator":
            if not node.args:
                continue
            selector = _extract_selector_text(node.args[0])
            if selector is None:
                continue
            if TESTID_ATTR_RE.search(selector):
                testid_attr_hits.append((node.lineno, selector))
            stripped = ATTR_BLOCK_RE.sub("", selector)
            if CLASS_TOKEN_RE.search(stripped):
                class_hits.append((node.lineno, selector))
            if ID_TOKEN_RE.search(stripped):
                id_hits.append((node.lineno, selector))
    return class_hits, id_hits, testid_attr_hits


def _scan_frontend_file(path: Path) -> tuple[list[tuple[int, str]], list[tuple[int, str]], list[tuple[int, str]]]:
    return _scan_source(path.read_text(encoding="utf-8"), filename=str(path))


class FrontendSelectorPolicyTests(unittest.TestCase):
    def test_no_data_testid_css_attribute_selectors(self):
        violations: list[str] = []
        for path in sorted(FRONTEND_DIR.glob("test_*.py")):
            _, _, testid_hits = _scan_frontend_file(path)
            for lineno, selector in testid_hits:
                violations.append(f"{path.name}:{lineno}: locator({selector!r})")
        self.assertEqual(
            violations,
            [],
            "Use get_by_test_id(...) instead of locator('[data-testid=...]'):\n" + "\n".join(violations),
        )

    def test_no_css_class_or_id_selectors(self):
        violations: list[str] = []
        for path in sorted(FRONTEND_DIR.glob("test_*.py")):
            class_hits, id_hits, _ = _scan_frontend_file(path)
            if class_hits:
                sample = ", ".join(f"L{ln}:{sel!r}" for ln, sel in class_hits[:5])
                violations.append(f"{path.name}: {len(class_hits)} CSS class selectors (e.g. {sample})")
            if id_hits:
                sample = ", ".join(f"L{ln}:{sel!r}" for ln, sel in id_hits[:5])
                violations.append(f"{path.name}: {len(id_hits)} CSS ID selectors (e.g. {sample})")
        self.assertEqual(
            violations,
            [],
            "Frontend tests must not use CSS class/ID selectors:\n" + "\n".join(violations),
        )

    def test_binop_and_compound_selector_detection(self):
        source = "\n".join(
            [
                'page.locator("[data-testid=" + test_id + "]")',
                'page.locator("[data-testid=" + "\'card\'" + "]")',
                'page.locator(".card-" + kind)',
                'page.locator(".card" + " .title")',
                'page.locator("#item-" + idx)',
                'page.locator("#main" + " #sub")',
                'page.locator(f".row-{idx}" + " .cell")',
                'page.locator(f"[data-testid={tid}]" + " button")',
            ]
        )
        class_hits, id_hits, testid_hits = _scan_source(source)
        self.assertEqual([ln for ln, _ in testid_hits], [1, 2, 8])
        self.assertEqual([ln for ln, _ in class_hits], [3, 4, 7])
        self.assertEqual([ln for ln, _ in id_hits], [5, 6])

    def test_non_add_binop_and_benign_strings_do_not_false_positive(self):
        source = "\n".join(
            [
                'page.locator(".btn" * 2)',
                'page.locator("#id-%s" % name)',
                "page.locator(a + b)",
                'page.locator("tr[data-key=" + key + "]")',
                'page.locator("section" + " > h2")',
                'page.locator(f\'[data-job="{num}"]\' + " button")',
            ]
        )
        class_hits, id_hits, testid_hits = _scan_source(source)
        self.assertEqual(class_hits, [])
        self.assertEqual(id_hits, [])
        self.assertEqual(testid_hits, [])
