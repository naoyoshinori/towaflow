import tempfile
import unittest
from pathlib import Path

import pytest
from tools.check_docs import failures

pytestmark = pytest.mark.domain_architecture


class Phase10DocumentationTests(unittest.TestCase):
    def test_active_documentation_links_and_terminology(self):
        self.assertEqual(failures(), [])

    def test_missing_same_file_and_cross_file_anchors_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "README.md").write_text(
                "# Title\n\n"
                "[ok](#title)\n"
                "[missing local](#nope)\n"
                "[ok cross](docs/guide.md#usage-guide)\n"
                "[missing cross](docs/guide.md#old-section)\n",
                encoding="utf-8",
            )
            (root / "docs" / "guide.md").write_text("# Usage Guide\n\n```md\n# Code Heading\n```\n", encoding="utf-8")
            problems = failures(root)
            self.assertEqual(
                problems,
                [
                    "README.md: missing anchor #nope",
                    "README.md: missing anchor docs/guide.md#old-section",
                ],
            )
            # Heading inside fenced code blocks must not count as a real anchor.
            (root / "README.md").write_text("[code](docs/guide.md#code-heading)\n", encoding="utf-8")
            self.assertEqual(failures(root), ["README.md: missing anchor docs/guide.md#code-heading"])

    def test_unused_docs_img_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            img_dir = root / "docs" / "img"
            img_dir.mkdir(parents=True)
            (img_dir / "used.png").write_bytes(b"png")
            (img_dir / "orphan.png").write_bytes(b"png")
            (root / "docs" / "guide.md").write_text("# Guide\n\n![Used](img/used.png)\n", encoding="utf-8")
            self.assertEqual(
                failures(root),
                ["docs/img/orphan.png: unused image not referenced by any documentation file"],
            )
