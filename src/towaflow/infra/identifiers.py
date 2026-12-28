"""Validation for immutable public resource identifiers."""

from __future__ import annotations

import re

from .errors import DomainError

IDENTIFIER_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


class InvalidIdentifier(DomainError):
    """Raised when a public identifier violates the shared contract."""


def validate_identifier(value: str, *, field: str = "identifier") -> str:
    """Return *value* when it is a canonical TowaFlow public identifier."""
    if not isinstance(value, str) or not IDENTIFIER_PATTERN.fullmatch(value):
        raise InvalidIdentifier(
            f"{field} must contain 1-64 lowercase ASCII letters, digits, or hyphens; "
            "it must start and end with a letter or digit"
        )
    return value
