"""Wording of the configuration errors of a Chat or a Job that has no Agent or Workflow, or a missing one.

The message names the Workspace, the Chat or Job that owns the selection, the resource type and, for a missing
definition, its public identifier snapshot (never an internal SQLite primary key)."""

from __future__ import annotations


def unset(kind: str, workspace_name: str, owner: str, number: int) -> str:
    """``kind`` is "Agent" or "Workflow"; ``owner`` is "Chat" or "Job"."""
    return f"{kind} is not configured for Workspace '{workspace_name}', {owner} #{number}"


def missing(kind: str, workspace_name: str, owner: str, number: int, reference: str | int | None = None) -> str:
    if isinstance(reference, str) and reference:
        return (
            f"Missing {kind} reference for Workspace '{workspace_name}', {owner} #{number}: "
            f"{owner} references {kind} '{reference}'"
        )
    return (
        f"Missing {kind} reference for Workspace '{workspace_name}', {owner} #{number}: "
        f"referenced {kind} no longer exists"
    )
