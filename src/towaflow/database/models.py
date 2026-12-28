"""Errors shared by current Database services."""


class DatabaseError(Exception):
    """Base class for Database errors."""


class NotFound(DatabaseError):
    """The requested Database object does not exist."""


class InvalidTransition(DatabaseError):
    """The requested state transition is not allowed."""


class InUse(DatabaseError):
    """The object cannot be removed while another object refers to it."""
