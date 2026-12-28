"""Test tier decorator bridging ``@deep`` annotations to pytest's ``deep`` marker.

Per-test timeouts are managed by ``pytest-timeout`` (configured in ``tests/conftest.py``), and
profile selection happens at collection time via ``pytest -m`` expressions.
"""

from __future__ import annotations

from typing import cast

import pytest


def deep[T](obj: T) -> T:
    """Mark a test class or method as belonging to the ``deep`` tier."""
    obj._towaflow_deep = True  # type: ignore[attr-defined]
    return cast(T, pytest.mark.deep(obj))
