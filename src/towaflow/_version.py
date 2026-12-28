"""Package version leaf module (imported by subpackages without touching the package root)."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("towaflow")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"
