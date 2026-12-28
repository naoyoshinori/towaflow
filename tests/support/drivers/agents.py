"""Dummy Command/ACP Agent and Workflow registration drivers for scenario tests.

The Command Agents live under ``tests/e2e/agents/`` and require no model, key, or network.
The fake ACP Agent script lives at ``tests/support/fake_acp.py``.
"""

from __future__ import annotations

import json
import shlex
import stat
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from tests.support.argline import argline
from tests.support.env.daemon import AGENT, VERIFY

if TYPE_CHECKING:
    from tests.support.env.app import RunningApp

FAKE_ACP = Path(__file__).resolve().parents[1] / "fake_acp.py"


def add_agent(
    app: RunningApp,
    identifier: str,
    mode: str,
) -> str:
    """Register a Command Agent that behaves as ``mode`` says, and return its identifier."""
    config = {
        "command": sys.executable,
        "options": argline(str(AGENT), mode),
    }
    body = {
        "name": identifier,
        "display_name": identifier,
        "type": "command",
        "config": config,
    }
    app.post("/agent-tools", body)
    return identifier


def workflow_body(identifier: str) -> dict:
    """A Workflow that passes when the ``ok`` Agent has written its file."""
    return {
        "name": identifier,
        "display_name": identifier,
        "type": "command",
        "config": {
            "command": sys.executable,
            "options": argline(str(VERIFY)),
            "timeout_sec": 30,
        },
    }


def add_workflow(app: RunningApp, workspace: str, identifier: str) -> str:
    """Register a Workflow of the Workspace that passes when the ``ok`` Agent has written its file, and return its
    identifier."""
    app.post(f"/workspaces/{workspace}/workflows", workflow_body(identifier))
    return identifier


def add_chat_agent(app: RunningApp, identifier: str, mode: str) -> str:
    """Register a Command Agent for Chats. The Chat's prompt reaches it through ``{{ prompt }}``."""
    config = {
        "command": sys.executable,
        "options": argline(str(AGENT), mode, "{{ prompt }}"),
    }
    body = {
        "name": identifier,
        "display_name": identifier,
        "type": "command",
        "config": config,
    }
    app.post("/agent-tools", body)
    return identifier


def add_acp_agent(
    app: RunningApp,
    identifier: str,
    scenario: dict,
    *,
    calls_file: Path | None = None,
    record_file: Path | None = None,
    session_settings: dict | None = None,
) -> str:
    """Register an ACP Agent that runs ``fake_acp.py`` with ``scenario`` (through a small shell script, because an
    ACP Agent's command takes no template). ``calls_file`` collects the RPC methods it received and ``record_file``
    what it started with."""
    folder = Path(tempfile.mkdtemp(prefix="towaflow-acp-", dir=app.temporary.name))  # removed when the app stops
    scenario_file = folder / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    env = [f"FAKE_ACP_SCENARIO={shlex.quote(str(scenario_file))}"]
    if calls_file is not None:
        env.append(f"FAKE_ACP_CALLS={shlex.quote(str(calls_file))}")
    if record_file is not None:
        env.append(f"FAKE_ACP_RECORD={shlex.quote(str(record_file))}")
    shim = folder / "acp-agent"
    shim.write_text(
        f'#!/bin/sh\n{" ".join(env)} exec {shlex.quote(sys.executable)} {shlex.quote(str(FAKE_ACP))} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    app.post(
        "/agent-tools",
        {
            "name": identifier,
            "display_name": identifier,
            "type": "acp",
            "config": {
                "command": str(shim),
                "options": "",
                "configs": [{"name": "Default", "session_settings": session_settings}] if session_settings else [],
            },
        },
    )
    return identifier


ASKING_SCENARIO = {
    "steps": [
        {"text": "before "},
        {
            "permission": {
                "id": "per_1",
                "toolCall": {
                    "toolCallId": "c1",
                    "name": "edit",
                    "kind": "edit",
                    "title": "a.txt",
                    "locations": [{"path": "a.txt"}],
                },
                "options": [
                    {"optionId": "once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "always", "name": "Allow always", "kind": "allow_always"},
                    {"optionId": "no", "name": "Deny", "kind": "reject_once"},
                ],
            }
        },
        {"text": "after"},
    ]
}


def add_asking_agent(app: RunningApp, identifier: str, scenario: dict | None = None) -> str:
    """Register an ACP Agent (the scripted fake) that asks a permission and then waits for a person: its Job is
    `user_input_required` until the request is answered or the Job is cancelled. ``scenario`` replaces the script."""
    return add_acp_agent(app, identifier, scenario or ASKING_SCENARIO)
