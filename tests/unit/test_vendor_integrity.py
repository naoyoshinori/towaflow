"""The vendored web libraries are what vendor/README.md says they are.

The checksums are computed from the files here and compared with vendor/SHA256SUMS, which tools/vendor_checksums.py
writes from the files; nothing in this test is a typed-in hash.
"""

from __future__ import annotations

import re
import unittest

import pytest
from tools.vendor_checksums import VENDOR, library_files, listing

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]

README = (VENDOR / "README.md").read_text(encoding="utf-8")
LICENSES = VENDOR / "licenses"

# file -> (the package's licence texts, a text each of them must contain, how the version appears in the file)
LIBRARIES = {
    "marked.esm.js": (("marked.txt",), ("MIT",), r"marked v(\d+\.\d+\.\d+)"),
    "purify.esm.js": (
        ("dompurify.txt", "dompurify-mpl.txt"),
        ("Apache License", "Mozilla Public License"),
        r"@license DOMPurify (\d+\.\d+\.\d+)",
    ),  # fmt: skip
    "mermaid.min.js": (
        ("mermaid.txt",),
        ("MIT",),
        r'\{version:"(\d+\.\d+\.\d+)"\},\w+=\w+\(\(\)=>\w+\.version,"getVersion"',
    ),
}


def readme_rows() -> dict[str, tuple[str, str]]:
    """File name -> (version, licence) from the table of vendor/README.md."""
    rows = {}
    for line in README.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[0].startswith("`") and cells[0].endswith(".js`"):
            rows[cells[0].strip("`")] = (cells[2], cells[3])
    return rows


class VendorIntegrityTests(unittest.TestCase):
    def test_every_library_the_readme_lists_is_there_and_nothing_else_is(self):
        self.assertEqual(set(readme_rows()), set(LIBRARIES))
        self.assertEqual({path.name for path in library_files()}, set(LIBRARIES))
        for name in LIBRARIES:
            self.assertGreater((VENDOR / name).stat().st_size, 1000, name)

    def test_the_files_match_their_checksums(self):
        recorded = (VENDOR / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertEqual(
            recorded,
            listing(),
            "a vendored file differs from vendor/SHA256SUMS; if it was replaced on purpose, "
            "run `python tools/vendor_checksums.py` and commit the new list",
        )

    def test_the_checksum_list_has_one_valid_line_per_file(self):
        lines = (VENDOR / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        self.assertEqual(sorted(line.split("  ", 1)[1] for line in lines), sorted(LIBRARIES))
        for line in lines:
            self.assertRegex(line, r"^[0-9a-f]{64}  \S+$")

    def test_each_library_has_its_licence_texts(self):
        for name, (files, words, _version) in LIBRARIES.items():
            for file, word in zip(files, words, strict=True):
                text = (LICENSES / file).read_text(encoding="utf-8")
                self.assertIn(word, text, f"{file} (licence of {name})")
        known = {file for files, _w, _v in LIBRARIES.values() for file in files}
        self.assertEqual({path.name for path in LICENSES.iterdir()}, known)  # no text without a library

    def test_no_library_points_at_a_source_map(self):
        for name in LIBRARIES:
            text = (VENDOR / name).read_text(encoding="utf-8", errors="replace")
            self.assertNotRegex(text, r"//[#@]\s*sourceMappingURL=", name)

    def test_the_readme_versions_are_the_versions_in_the_files(self):
        rows = readme_rows()
        for name, (_files, _words, pattern) in LIBRARIES.items():
            text = (VENDOR / name).read_text(encoding="utf-8", errors="replace")
            found = set(re.findall(pattern, text))
            self.assertEqual(found, {rows[name][0]}, f"{name}: the file says {found}, the README {rows[name][0]}")

    def test_the_readme_licences_match_the_licence_texts(self):
        rows = readme_rows()
        self.assertEqual(rows["marked.esm.js"][1], "MIT")
        self.assertEqual(rows["mermaid.min.js"][1], "MIT")
        self.assertEqual(rows["purify.esm.js"][1], "MPL-2.0 OR Apache-2.0")
        self.assertIn("Mozilla Public License 2.0", (VENDOR / "purify.esm.js").read_text(encoding="utf-8")[:400])
        self.assertIn("MIT License", (VENDOR / "marked.esm.js").read_text(encoding="utf-8")[:400])
