"""Optimistic locking shared by the domain services and the Web API.

A service takes the versions the caller expects (an If-Match list or ``None``) and refuses a change when the stored
resource is at another version. How the expectation is read from a request is the API's business.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

# ``parse_if_match()`` returns this: entity-tag versions, ``"*"`` for any, ``None`` when no condition was sent.
ExpectedVersion = Sequence[int | str] | None


class VersionConflict(ValueError):
    """The resource is not at a version the caller expected."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details


def check_expected_version(expected: ExpectedVersion, current_version: int) -> None:
    if expected is None or "*" in expected or current_version in expected:
        return
    raise VersionConflict(f"precondition failed: resource is at version v{current_version}")
