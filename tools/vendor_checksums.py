"""Write src/towaflow/web/vendor/SHA256SUMS from the vendored files as they are now.

Run it after replacing a vendored library (see vendor/README.md). The test
tests/unit/test_vendor_integrity.py compares the files with this list, so an edited or damaged file is noticed.
The values are always computed from the files, never typed.

Usage: python tools/vendor_checksums.py
"""

from __future__ import annotations

import hashlib
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[1] / "src" / "towaflow" / "web" / "vendor"


def library_files(vendor: Path = VENDOR) -> list[Path]:
    return sorted(vendor.glob("*.js")) + sorted(vendor.glob("*.mjs"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listing(vendor: Path = VENDOR) -> str:
    return "".join(f"{sha256(path)}  {path.name}\n" for path in library_files(vendor))


if __name__ == "__main__":
    (VENDOR / "SHA256SUMS").write_text(listing(), encoding="utf-8")
    print(f"wrote {VENDOR / 'SHA256SUMS'}")
