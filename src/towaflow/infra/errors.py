"""Shared domain exception hierarchy for TowaFlow services."""

from __future__ import annotations


class DomainError(ValueError):
    """Base error for invalid domain input or business rule violations (HTTP 400)."""


class NotFoundError(DomainError):
    """Base error for missing resources (HTTP 404)."""


class ConflictError(DomainError):
    """Base error for state or uniqueness conflicts (HTTP 409)."""
