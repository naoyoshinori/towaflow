"""Answering an ACP Agent's permission request without asking, when a saved rule of the Workspace matches it.

The rules are read from the Database at every request, so deleting one stops it from the next request on. Each approval
is written to the Audit Log and the Daemon log. The Agent is always told "allow once"; what a rule is and how a
request is named exactly are in permission_policy.py. There is no other way to be approved: not even TowaFlow's own
tools, which a new Workspace starts with as rules."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from ..database import Database
from ..database.tables import WorkspaceRow
from ..infra import logs
from ..infra.permission_policy import extract_permission_rule, permission_tool_label
from .agent_requests import AgentRequest
from .audit import record_audit
from .permission_rules import find_rule


@dataclass(frozen=True)
class MatchedRule:
    workspace: str
    rule: str
    rule_id: int
    rule_kind: str
    rule_tool_name: str
    rule_match_target: str


class AutoApprover:
    """One turn's judge: the rule that approves a request, or None to ask the person."""

    def __init__(
        self,
        database: Database,
        workspace_id: int,
        workspace: str,
        *,
        owner: str,
        number: int,
        cwd: PurePath | str | None,
        container_mode: bool = False,
        agent: str = "",
    ) -> None:
        self.database = database
        self.workspace_id = workspace_id
        self.workspace = workspace
        self.owner = owner
        self.number = number
        self.cwd = cwd
        self.container_mode = container_mode
        self.agent = agent

    def set_runtime_context(self, *, cwd: PurePath | str, container_mode: bool) -> None:
        """Update the live working directory once a container session negotiates its ``cwd`` via ``runner.hello``."""
        self.cwd = cwd
        self.container_mode = container_mode

    def match(self, request: AgentRequest, *, tool_call: dict[str, Any] | None = None) -> MatchedRule | None:
        """Check whether a saved rule of this Workspace matches ``request``, without auditing or side effects."""
        if request.kind != "permission":
            return None
        spec = extract_permission_rule(tool_call, cwd=self.cwd, container_mode=self.container_mode)
        if spec is None:
            raw_kind = tool_call.get("kind") if isinstance(tool_call, dict) else None
            logs.event(
                "agent",
                "Permission request has no matchable rule",
                level=logging.DEBUG,
                workspace=self.workspace,
                **{self.owner: self.number},
                tool=permission_tool_label(tool_call),
                kind=raw_kind if isinstance(raw_kind, str) else None,
            )
            return None
        with self.database.read() as session:
            saved = find_rule(session, self.workspace_id, spec)
            if saved is None:
                logs.event(
                    "agent",
                    "Permission request did not match any saved rule",
                    level=logging.DEBUG,
                    workspace=self.workspace,
                    **{self.owner: self.number},
                    rule_kind=spec.kind,
                    rule_tool_name=spec.tool_name,
                )
                return None
            ws = session.get(WorkspaceRow, self.workspace_id)
            workspace_name = ws.name if ws is not None else self.workspace
            return MatchedRule(
                workspace=workspace_name,
                rule=saved.label or f"{saved.kind}:{saved.tool_name}",
                rule_id=saved.id,
                rule_kind=saved.kind,
                rule_tool_name=saved.tool_name,
                rule_match_target=saved.match_target,
            )

    def record_approval(self, matched: MatchedRule, *, tool_call: dict[str, Any] | None = None) -> str:
        """Write the audit and daemon log entries for an automatic approval and return the rule label."""
        tool = tool_call if isinstance(tool_call, dict) else {}
        paths = [
            str(loc["path"])[:500]
            for loc in (tool.get("locations") or [])[:20]
            if isinstance(loc, dict) and "path" in loc
        ]
        what = permission_tool_label(tool)
        detail = {
            "workspace": matched.workspace,
            "owner": self.owner,
            self.owner: self.number,
            "rule": matched.rule,
            "rule_id": matched.rule_id,
            "rule_kind": matched.rule_kind,
            "rule_tool_name": matched.rule_tool_name,
            "rule_match_target": matched.rule_match_target,
            "tool": what,
            "kind": tool.get("kind") if isinstance(tool.get("kind"), str) else None,
            "paths": paths,
            "agent": self.agent,
        }
        with self.database.transaction() as session:
            record_audit(session, "agent_permission.auto_approved", "agent", "runtime", detail)
        logs.event(
            "agent",
            "Permission auto-approved",
            workspace=matched.workspace,
            **{self.owner: self.number},
            rule=matched.rule,
            tool=what,
        )
        return matched.rule

    def __call__(self, request: AgentRequest, *, tool_call: dict[str, Any] | None = None) -> str | None:
        matched = self.match(request, tool_call=tool_call)
        if matched is None:
            return None
        return self.record_approval(matched, tool_call=tool_call)
