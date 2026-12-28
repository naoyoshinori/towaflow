"""What a credential may do: the one place that defines roles and decides.

Every credential holds one **role** (``viewer < user < admin``) and a **Workspace scope** (either every Workspace ``*``
or a set of named Workspaces; ``admin`` always applies to every Workspace):

* ``viewer`` — read-only in its allowed Workspaces, plus read-only access to shared Knowledge, Agent Presets, Agent
  Tool summaries, client preferences, and common authenticated routes.
* ``user`` — everything ``viewer`` can do, plus all work and settings inside its allowed Workspaces (Tasks, Chats,
  Jobs, Memory, Queues, Workflows, Workspace settings, permission rules), shared Knowledge and Agent Presets mutations,
  and client preferences updates.
* ``admin`` — always applies to every Workspace (``*``). Everything ``user`` can do across all Workspaces, plus
  creating Workspaces, managing Agent Tools, System runtime settings, Audit logs, and API Tokens.

The route table (``api/policy.py``) names what each route needs with the words defined here; :func:`permits` answers
whether a credential has it.
"""

from __future__ import annotations

ROLES = ("viewer", "user", "admin")
EVERYWHERE = "*"  # the Workspace name that stands for every Workspace in a token's ``workspaces``


def is_role(value: object) -> bool:
    return value in ROLES


def at_least(held: str | None, needed: str) -> bool:
    """Whether the role ``held`` (None: no access) is as strong as ``needed``."""
    return held is not None and is_role(held) and is_role(needed) and ROLES.index(held) >= ROLES.index(needed)


def permits(principal, need: str, workspace_id: int | None = None) -> bool:
    """Whether ``principal`` holds at least ``need`` (``viewer``, ``user``, ``admin``), and—when ``workspace_id`` is
    given—has access to that Workspace."""
    if not is_role(need):
        return False
    if workspace_id is not None:
        return at_least(principal.role_in(workspace_id), need)
    return at_least(principal.role, need)
