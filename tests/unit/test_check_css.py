"""Unit tests for the static CSS guardrail checker (tools/check_css.py)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest

from tools.check_css import check_css_files

pytestmark = pytest.mark.domain_platform


class CheckCssTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = []
            for name, content in files.items():
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                paths.append(p)
            return check_css_files(paths, root=root)

    def test_valid_tokenized_css_passes(self):
        errors = self._run(
            {
                "tokens.css": (
                    ":root { --radius-md: 0.5rem; --shadow-popup: 0 8px 24px rgba(0,0,0,.14); "
                    "--z-panel: 30; --sel-bar: #64748b; --focus-ring: rgba(56, 189, 248, 0.25); }"
                ),
                "components.css": (
                    ".card { border-radius: var(--radius-md); box-shadow: var(--shadow-popup); "
                    "z-index: var(--z-panel); }\n"
                    ".row { border-radius: 0; box-shadow: inset 3px 0 0 var(--sel-bar); }\n"
                    ".dot { border-radius: 50%; }\n"
                    ".inp:focus { box-shadow: 0 0 0 3px var(--focus-ring); }\n"
                    ".dyn { width: var(--js-width, 10rem); }\n"
                ),
            }
        )
        self.assertEqual(errors, [])

    def test_catches_undefined_var_raw_tokens_and_unbalanced_braces(self):
        errors = self._run(
            {
                "tokens.css": ":root { --radius-md: 0.5rem; }",
                "bad.css": (
                    ".a { color: var(--missing-token); border-radius: 10px; z-index: 99; "
                    "box-shadow: 0 4px 12px rgba(0, 0, 0, 0.2); }\n"
                    ".b { color: red;\n"
                ),
            }
        )
        joined = "\n".join(errors)
        self.assertIn("undefined CSS custom property '--missing-token'", joined)
        self.assertIn("raw border-radius '10px'", joined)
        self.assertIn("raw z-index '99'", joined)
        self.assertIn("raw box-shadow", joined)
        self.assertIn("unmatched opening brace", joined)
