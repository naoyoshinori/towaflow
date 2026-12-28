"""Collecting input errors so one response can report all of them (docs/design/validation.md).

A service runs its own checks for a create or update and adds what it finds here; it does not run the main operation
while anything has been collected. This module only collects and reports: it decides no rule, order or operation.
Names are the request field names, dot-separated when nested (docs/design/validation.md, "Input Validation Policy
field"). One message per field: a second reason for the same field is added to its message.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldError:
    name: str
    message: str


class ValidationFailed(ValueError):
    """The input has errors. ``conflict`` is true when every error is a conflict with existing data (a duplicate) and
    none is an ordinary invalid value: the API answers 409 then, and 400 otherwise. The text is the first message."""

    def __init__(self, errors: list[FieldError], conflict: bool = False) -> None:
        super().__init__(errors[0].message if errors else "invalid input")
        self.errors = errors
        self.conflict = conflict


class Validation:
    def __init__(self) -> None:
        self._messages: dict[str, list[str]] = {}
        self._invalid: set[str] = set()  # fields that have an ordinary invalid value; the rest are conflicts

    def add(self, name: str, message: str) -> None:
        """An invalid value in field ``name``."""
        self._messages.setdefault(name, []).append(message)
        self._invalid.add(name)

    def conflict(self, name: str, message: str) -> None:
        """Field ``name`` conflicts with existing data, such as a name that is taken."""
        self._messages.setdefault(name, []).append(message)

    def has_errors(self) -> bool:
        return bool(self._messages)

    def failed(self, name: str) -> bool:
        """Whether field ``name`` has an error already; a check that depends on it can be skipped."""
        return name in self._messages

    def raise_if_any(self) -> None:
        if self._messages:
            errors = [FieldError(name, " ".join(messages)) for name, messages in self._messages.items()]
            raise ValidationFailed(errors, conflict=not self._invalid)
