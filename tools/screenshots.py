"""Capture deterministic documentation and UI review screenshots from the current Web UI.

The Web UI is served from the checked-in files. Its `/api/v1` requests are answered by a real daemon that runs on
a disposable home seeded with demo data through the real services, so the responses always have the current API
shape. Timestamps and the work directory are replaced by fixed values. Nothing touches a real TowaFlow home.

Requires the pinned development dependencies and a Playwright Chromium installation:
    python -m pip install --require-hashes -r requirements.txt -r requirements-dev.txt
    python -m playwright install chromium
    PYTHONPATH=src python tools/screenshots.py
    PYTHONPATH=src python tools/screenshots.py --review
"""

from __future__ import annotations

import argparse
import http.client
import json
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import delete, select

from towaflow.infra import executables
from towaflow.services.presets import PresetService
from towaflow.services.agent_requests import AgentRequest, AgentRequestService
from towaflow.services.chats import ChatService
from towaflow.services.client_preferences import ClientPreferenceService
from towaflow.infra.clock import now_utc
from towaflow.daemon_server import build
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.workflows import WorkflowService
from towaflow.initialize import initialize_home
from towaflow.infra.job_artifacts import artifact_directory, write_summary, write_text
from towaflow.services.jobs import JobService
from towaflow.services.knowledge import KnowledgeService
from towaflow.database import Database
from towaflow.database.tables import (
    AuditRow,
    ChatRow,
    JobRow,
    MessageRow,
    NotificationRow,
    WorkspaceRow,
)
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.queues import QueueConflict, QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService
import contextlib

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "towaflow" / "web"
DEFAULT_OUTPUT = ROOT / "docs" / "img"
DEFAULT_REVIEW_OUTPUT = Path(tempfile.gettempdir()) / "towaflow-ui-review"
WORKSPACE = "tidepool"
DOCS_WORKSPACE = "tidepool-docs"

# Tuple format: (filename, fragment, width, height[, click_selectors[, right_panel_width]])
SHOTS = (
    (
        "chat-tool-log.png",
        f"#/w/{WORKSPACE}/chat/1",
        1440,
        900,
        (
            '[data-testid="tool-group"] > summary',
            '[data-testid="tool-row"][data-call-id="chat_tool_3"] > summary',
        ),
    ),
    (
        "chat-tasks.png",
        f"#/w/{WORKSPACE}/chat/1",
        1440,
        900,
        '.center-panel .panel-toggle[data-panel="right"]',
        "22rem",
    ),
    ("tasks.png", f"#/w/{WORKSPACE}/tasks", 1440, 900),
    ("queue-chat.png", f"#/w/{WORKSPACE}/queue/2/job/6/chat", 1440, 900),
    ("run-history.png", f"#/w/{WORKSPACE}/history", 1440, 900),
    ("job-workflow-log.png", f"#/w/{WORKSPACE}/history/1/log", 1440, 900),
    (
        "agents.png",
        "#/agents/tools",
        1440,
        900,
        'tr[data-key]:has-text("Antigravity CLI")',
    ),
    ("presets.png", "#/agents/presets", 1440, 900),
    ("settings-workspaces.png", "#/settings/workspaces", 1440, 900),
    ("settings-container-profiles.png", "#/settings/container-profiles", 1440, 900),
    ("knowledge.png", "#/knowledge", 1440, 900),
    # last: mutates the running Job (#6) so earlier shots show it running
    ("chat-permission-card.png", f"#/w/{WORKSPACE}/queue/2/job/6", 1440, 900),
    ("notifications.png", f"#/w/{WORKSPACE}/queue/1", 1440, 900, ".notif-btn"),
    # switch running queue to Queue 1 so queue.png shows a running Job alongside waiting and held Jobs
    ("queue.png", f"#/w/{WORKSPACE}/queue/1", 1440, 900),
)

# Review-only desktop shots (not committed to docs/img/); captured with --review into a temporary directory.
REVIEW_SHOTS = (
    ("new-chat.png", f"#/w/{WORKSPACE}/chat", 1440, 900),
    ("queue-chat-finished.png", f"#/w/{WORKSPACE}/queue/1/job/2/chat", 1440, 900),
    ("agents-flyout.png", "#/agents/tools", 1440, 900, "[data-agents-menu]"),
    (
        "task-modal.png",
        f"#/w/{WORKSPACE}/chat/1",
        1440,
        900,
        ('.center-panel .panel-toggle[data-panel="right"]', "a.task-link"),
    ),
    ("notifications-empty.png", f"#/w/{WORKSPACE}/queue/1", 1440, 900, ".notif-btn"),
    ("notifications-floating.png", f"#/w/{WORKSPACE}/tasks", 1440, 900),
)

# Review-only mobile shots (390x844) written under <output>/mobile/ with --review or --review --mobile.
MOBILE_REVIEW_SHOTS = (
    ("mobile/chat.png", f"#/w/{WORKSPACE}/chat/1", 390, 844),
    ("mobile/tasks.png", f"#/w/{WORKSPACE}/tasks", 390, 844),
    ("mobile/queue.png", f"#/w/{WORKSPACE}/queue/1", 390, 844),
    ("mobile/run-history.png", f"#/w/{WORKSPACE}/history", 390, 844),
    ("mobile/knowledge.png", "#/knowledge", 390, 844),
    ("mobile/settings.png", "#/settings/general", 390, 844),
    ("mobile/notifications.png", f"#/w/{WORKSPACE}/tasks", 390, 844, ".notif-btn"),
)

# Shots that intentionally display floating notification cards (.popup-notes) instead of suppressing them.
SHOW_POPUPS = frozenset({"notifications-floating.png"})

LAUNCH_TOKEN = "screenshot-launch-token"
FIXED_TIME = "2026-01-15T09:30:00Z"
_FIXED_TIME_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "pinned_at",
        "resolved_at",
        "last_used",
        "revoked_at",
    }
)


# The demo Agents and Workflows use commands that are not installed.
executables.find = lambda command: command


def _add_message(database: Database, model, target_id: int, role: str, text: str) -> None:
    with database.transaction() as session:
        conversation_id = session.get(model, target_id).conversation_id
        if role == "tool":
            row = MessageRow(
                conversation_id=conversation_id,
                role="tool",
                kind="tool_call",
                content="",
                payload=text,
                created_at=now_utc(),
            )
        elif role == "system":
            row = MessageRow(
                conversation_id=conversation_id,
                role="system",
                kind="system_notice",
                content=text,
                created_at=now_utc(),
            )
        else:
            row = MessageRow(
                conversation_id=conversation_id,
                role=role,
                kind="text",
                content=text,
                created_at=now_utc(),
            )
        session.add(row)


def add_job_message(database: Database, job_id: int, role: str, text: str) -> None:
    """Write a message in a Job's conversation as the runtime does."""
    _add_message(database, JobRow, job_id, role, text)


def add_chat_message(database: Database, chat_id: int, role: str, text: str) -> None:
    """Write a message in a Chat's conversation (used for tool call rows)."""
    _add_message(database, ChatRow, chat_id, role, text)


def tool_json(
    call_id: str,
    tool: str,
    title: str,
    status: str,
    *,
    input_text: str | None = None,
    output_text: str | None = None,
) -> str:
    payload: dict[str, str] = {"call_id": call_id, "tool": tool, "title": title, "status": status}
    if input_text:
        payload["input"] = input_text
    if output_text:
        payload["output"] = output_text
    return json.dumps(payload, ensure_ascii=False)


def _open_database(home: Path) -> Database:
    """Open the demo database with domain notification and configuration-issue hooks installed."""
    database = Database(home / "towaflow.db")
    install_database_hooks(database)
    return database


def seed_running(home: Path) -> None:
    """Start a Job in the second Queue after the Daemon starts (startup recovery cancels pre-existing running Jobs)."""
    database = _open_database(home)
    try:
        tasks = TaskService(database)
        jobs = JobService(database)
        queues = QueueService(database)
        task = tasks.create(
            WORKSPACE,
            title="Add a CSV export button",
            content=(
                "Add an **Export CSV** button to the check-in history.\n\n"
                "- Export the rows that match the current filters\n"
                "- Name the file `tidepool-checkins-YYYY-MM-DD.csv`"
            ),
            status="in_progress",
            who="daemon",
            client="web-api",
        )
        running = jobs.create(
            WORKSPACE,
            task_number=task.number,
            queue_number=2,
            who="daemon",
            client="web-api",
        )
        queues.start(WORKSPACE, 2, who="daemon", client="web-api")
        jobs.begin_next(WORKSPACE, 2, who="scheduler", client="runtime")
        add_job_message(
            database,
            running.id,
            "user",
            "Add a CSV export button\n\nAdd an Export CSV button to the check-in history.",
        )
        add_job_message(
            database,
            running.id,
            "tool",
            tool_json(
                "call_csv_1",
                "read_file",
                "web/checkins.js",
                "completed",
                input_text='{"path": "web/checkins.js"}',
                output_text="export function renderCheckins(rows) { ... }",
            ),
        )
        add_job_message(
            database,
            running.id,
            "assistant",
            "I added the button and I am writing a test for the file name and for an empty history.",
        )
    finally:
        database.close()


def seed_permission(home: Path) -> None:
    """Make the running Job ask for a permission, as an ACP Agent does."""
    database = _open_database(home)
    try:
        with database.transaction() as session:
            workspace_id = session.scalar(select(WorkspaceRow.id).where(WorkspaceRow.name == WORKSPACE))
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace_id, JobRow.state == "running"))
            job_id, number = job.id, job.number
        payload = {
            "permission": "bash",
            "patterns": ["Run npm test"],
            "metadata": {"title": "Run npm test", "kind": "execute", "input": {"command": "npm test"}},
            "tool": {"message_id": "msg_1", "call_id": "call_1"},
            "child_session": False,
            "supports_remember": True,
            "remember_rule": {"kind": "execute", "tool_name": "bash", "match_target": "npm test", "label": "npm test"},
        }
        request = AgentRequest("permission", "per_demo", "ses_demo", payload)
        AgentRequestService(database).record("job", workspace_id, job_id, request, source="acp")
        JobService(database).await_user(WORKSPACE, number)
    finally:
        database.close()


def seed_queue_main_running(home: Path) -> None:
    """Cancel Queue 2 and start Queue 1 so queue.png shows a running Job, two waiting Jobs, and a held Job."""
    database = _open_database(home)
    try:
        tasks = TaskService(database)
        jobs = JobService(database)
        queues = QueueService(database)
        queues.cancel(WORKSPACE, 2, who="daemon", client="web-api")
        extra_task = tasks.create(
            WORKSPACE,
            title="Add weekly streak digest email",
            content="Send a weekly summary of completed habits every Sunday evening.",
            status="todo",
            who="daemon",
            client="web-api",
        )
        jobs.create(
            WORKSPACE,
            task_number=extra_task.number,
            queue_number=1,
            who="daemon",
            client="web-api",
        )
        queues.start(WORKSPACE, 1, who="daemon", client="web-api")
        jobs.begin_next(WORKSPACE, 1, who="scheduler", client="runtime")
    finally:
        database.close()


def seed_clear_notifications(home: Path) -> None:
    """Remove active notifications so notifications-empty.png verifies the empty bell panel."""
    database = Database(home / "towaflow.db")
    try:
        with database.transaction() as session:
            session.execute(delete(NotificationRow))
    finally:
        database.close()


def seed_review_notification(home: Path) -> None:
    """Make Queue 1's running Job ask for permission so floating notification cards appear."""
    database = _open_database(home)
    try:
        with database.transaction() as session:
            workspace_id = session.scalar(select(WorkspaceRow.id).where(WorkspaceRow.name == WORKSPACE))
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace_id, JobRow.state == "running"))
            job_id, number = job.id, job.number
        payload = {
            "permission": "bash",
            "patterns": ["Run npm test"],
            "metadata": {"title": "Run npm test", "kind": "execute", "input": {"command": "npm test"}},
            "tool": {"message_id": "msg_review_1", "call_id": "call_review_1"},
            "child_session": False,
            "supports_remember": True,
            "remember_rule": {"kind": "execute", "tool_name": "bash", "match_target": "npm test", "label": "npm test"},
        }
        request = AgentRequest("permission", "per_review_demo", "ses_review_demo", payload)
        AgentRequestService(database).record("job", workspace_id, job_id, request, source="acp")
        JobService(database).await_user(WORKSPACE, number)
    finally:
        database.close()


PREPARE = {
    "chat-permission-card.png": seed_permission,
    "queue.png": seed_queue_main_running,
    "notifications-empty.png": seed_clear_notifications,
    "notifications-floating.png": seed_review_notification,
}


ACTIONS: dict[str, object] = {}

# Focused element clips (selectors union + padding in CSS pixels) for inline guide callouts.
CLIPS: dict[str, tuple[tuple[str, ...], int]] = {
    "chat-tool-log.png": (('[data-testid="tool-group"]',), 10),
    "chat-permission-card.png": ((".perm-card",), 12),
}


def _compute_clip(page, selectors: tuple[str, ...], pad: int) -> dict[str, float]:
    rect = page.evaluate(
        """([sels, pad]) => {
            let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
            for (const sel of sels) {
                for (const el of document.querySelectorAll(sel)) {
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    left = Math.min(left, r.left);
                    top = Math.min(top, r.top);
                    right = Math.max(right, r.right);
                    bottom = Math.max(bottom, r.bottom);
                }
            }
            if (!Number.isFinite(left)) return null;
            const x = Math.max(0, Math.floor(left - pad));
            const y = Math.max(0, Math.floor(top - pad));
            const maxW = window.innerWidth - x;
            const maxH = window.innerHeight - y;
            return {
                x,
                y,
                width: Math.min(maxW, Math.ceil(right - x + pad)),
                height: Math.min(maxH, Math.ceil(bottom - y + pad)),
            };
        }""",
        [list(selectors), pad],
    )
    if not rect:
        raise RuntimeError(f"Could not compute clip region for selectors: {selectors}")
    return rect


def seed(home: Path) -> None:
    """Create the realistic Tidepool product workspace, ACP agent, workflows, tasks, queues, and tokens."""
    initialize_home(home)
    work = home / "workspace" / WORKSPACE
    (work / "web").mkdir(parents=True)
    docs_work = home / "workspace" / DOCS_WORKSPACE
    docs_work.mkdir(parents=True)
    database = _open_database(home)
    try:
        agent_tools = AgentToolService(database)
        with contextlib.suppress(Exception):
            agent_tools.delete("antigravity-cli", who="daemon", client="web-api")
        agent_tools.create(
            name="antigravity-cli",
            display_name="Antigravity CLI",
            type="acp",
            command="agy",
            options="acp",
            configs=[
                {
                    "name": "Default",
                    "session_settings": {
                        "model": "gemini-4-hydrogen",
                        "thought_level": "high",
                        "mode": "auto",
                    },
                }
            ],
            who="daemon",
            client="web-api",
        )
        AgentToolService(database).create(
            name="opencode-cli",
            display_name="OpenCode CLI",
            type="command",
            command="opencode",
            options="run --session ses_{{ session_id }} {{ prompt }}",
            who="daemon",
            client="web-api",
        )
        library = KnowledgeService(database)
        notes = (
            (
                "Add unit tests for a module",
                "# Goal\n\nCover the public functions with unit tests.\n\n- Name each test after the behaviour",
            ),
            (
                "Fix a reported bug",
                "Reproduce the problem with a failing test first, then fix it and describe the cause.",
            ),
            ("Update the changelog", "Add a line under the unreleased heading for every user-visible change."),
            (
                "Review a pull request",
                "# Checklist\n\n1. Does it do what it says?\n2. Are there tests?\n3. Are the docs updated?",
            ),
            ("Rename a public function", "Change the name everywhere, including the documentation. Keep no alias."),
            ("Write release notes", "Summarise the changes for a reader who has not followed the work."),
        )
        for title, body in notes:
            library.create(type="task", title=title, content=body, who="daemon", client="web-api")
        library.create(
            type="instruction",
            title="Release a version",
            content=(
                "## Release checklist\n\n"
                "1. Update the changelog under the new version heading\n"
                "2. Run `pytest` and frontend checks cleanly\n"
                "3. Tag the release commit (`vX.Y.Z`)\n"
                "4. Publish the release notes"
            ),
            favorite=True,
            who="daemon",
            client="web-api",
        )
        impl_inst = library.create(
            type="instruction",
            title="Implementation guidelines",
            content=(
                "- Keep domain rules in services under `src/tidepool/`\n"
                "- Add unit tests for every edge case and validation error\n"
                "- Keep diffs focused and update docs when behaviour changes"
            ),
            favorite=True,
            who="daemon",
            client="web-api",
        )
        library.create(
            type="instruction",
            title="Commit messages",
            content="Write the subject in the imperative and keep it under 72 characters.",
            favorite=True,
            who="daemon",
            client="web-api",
        )
        library.create(
            type="note",
            title="Flaky test on slow machines",
            content="The reminder test needs a retry under load.",
            who="daemon",
            client="web-api",
        )
        # the shots show Queues, Jobs and Run History
        ClientPreferenceService(database).patch_namespace(
            "towaflow.web", {"background_automation": True}, who="daemon", client="web-api"
        )
        presets = PresetService(database)
        for preset in presets.list():
            presets.update(
                preset.id,
                agent_tool_name="antigravity-cli",
                who="daemon",
                client="web-api",
            )
        default_preset = next(p for p in presets.list() if p.name == "Task")

        workspaces = WorkspaceService(database)
        workspaces.set_archived("default", True, who="daemon", client="web-api")
        workspaces.create(
            name=WORKSPACE,
            display_name="Tidepool app",
            work_directory=str(work),
            who="daemon",
            client="web-api",
        )
        (work / "AGENTS.md").write_text(
            "Tidepool is a Python (FastAPI) + vanilla JS habit tracker.\n"
            "- Keep domain rules in services under src/tidepool/\n"
            "- Add tests for every API validation error and UI flow\n",
            encoding="utf-8",
        )
        workspaces.create(
            name=DOCS_WORKSPACE,
            display_name="Tidepool Docs",
            work_directory=str(docs_work),
            who="daemon",
            client="web-api",
        )
        WorkflowService(database).create(
            WORKSPACE,
            name="act",
            display_name="GitHub Actions (act)",
            type="command",
            command="act",
            options="push -W .github/workflows/checks.yml",
            who="daemon",
            client="web-api",
        )
        WorkflowService(database).create(
            WORKSPACE,
            name="pytest",
            display_name="CI Checks (pytest)",
            type="command",
            command="pytest",
            options="-q",
            timeout_sec=300,
            who="daemon",
            client="web-api",
        )

        tokens = TokenService(database)
        tokens.create(
            name="github-ci",
            role="user",
            workspaces=[WORKSPACE],
            expires_at="2027-06-01T00:00:00Z",
            who="daemon",
            client="web-api",
        )
        tokens.create(
            name="cli-monitoring",
            role="admin",
            workspaces=["*"],
            expires_at=None,
            who="daemon",
            client="web-api",
        )
        tokens.create(
            name="old-ci-runner",
            role="user",
            workspaces=[WORKSPACE],
            expires_at="2026-01-01T00:00:00Z",
            who="daemon",
            client="web-api",
        )
        tokens.create(
            name="temp-laptop",
            role="viewer",
            workspaces=[WORKSPACE],
            expires_at=None,
            who="daemon",
            client="web-api",
        )
        tokens.revoke("temp-laptop", who="daemon", client="web-api")

        chats = ChatService(database)
        chat1 = chats.create(
            WORKSPACE,
            title="Plan streak reminders",
            agent_tool_name="antigravity-cli",
            agent_config_name="Default",
            who="daemon",
            client="web-api",
        )
        chats.add_message(
            WORKSPACE,
            1,
            role="user",
            text=(
                "Tidepool is a habit tracker. Add a daily email when a habit's streak is at risk, "
                "and keep unsubscribe working."
            ),
            instructions=[f"{impl_inst.title}\n\n{impl_inst.content}"],
            who="daemon",
            client="web-api",
        )
        add_chat_message(
            database,
            chat1.id,
            "tool",
            tool_json(
                "chat_tool_1",
                "read_file",
                "src/tidepool/habits/streak.py",
                "completed",
                input_text='{"path": "src/tidepool/habits/streak.py"}',
                output_text=(
                    "def is_at_risk(habit, now_local):\n"
                    "    return habit.current_streak >= 2 and not habit.checked_in_on(now_local.date())"
                ),
            ),
        )
        add_chat_message(
            database,
            chat1.id,
            "tool",
            tool_json(
                "chat_tool_2",
                "read_file",
                "src/tidepool/email/mailer.py",
                "completed",
                input_text='{"path": "src/tidepool/email/mailer.py"}',
                output_text="def send_reminder(user, habit, unsubscribe_token): ...",
            ),
        )
        add_chat_message(
            database,
            chat1.id,
            "tool",
            tool_json(
                "chat_tool_3",
                "bash",
                "pytest tests/test_streak.py -q",
                "completed",
                input_text='{"command": "pytest tests/test_streak.py -q"}',
                output_text="....\n4 passed in 0.42s",
            ),
        )
        chats.add_message(
            WORKSPACE,
            1,
            role="assistant",
            text=(
                "I checked `streak.py`, `mailer.py`, and the existing streak tests. "
                "Here is the plan for daily streak reminders:\n\n"
                "- **Schedule**: Send **one reminder a day** at `08:00` in the user's local time zone.\n"
                "- **At-risk check**: Notify only when a streak is active (`>= 2` days) with no check-in today.\n"
                "- **Unsubscribe**: Reuse `mailer.send_reminder()` with a signed token and skip opted-out users.\n\n"
                "| Case | Test |\n| --- | --- |\n"
                "| Already checked in today | `test_skips_checked_in_habits` |\n"
                "| Time zone boundary | `test_uses_local_time` |\n"
                "| Unsubscribed user | `test_respects_unsubscribe` |\n\n"
                "If this looks good, I can turn it into a Task or implement `reminders.py` next."
            ),
            who="agent",
            client="runtime",
        )

        tasks = TaskService(database)
        tasks.create(
            WORKSPACE,
            title="Add streak reminders",
            content=(
                "Send a reminder email when a habit's streak is **at risk**.\n\n"
                "## Acceptance criteria\n\n"
                "- Sent once a day at 08:00 in the person's time zone\n"
                "- Skipped when the habit is already checked in today\n"
                "- Every email has a working unsubscribe link"
            ),
            status="in_progress",
            chat_number=1,
            who="daemon",
            client="web-api",
        )
        tasks.create(
            WORKSPACE,
            title="Show field-level errors on sign-up",
            content=(
                "Show the error **under the field** that has the problem, not in a banner.\n\n"
                "1. Mark the input and explain the problem below it\n"
                "2. Move the focus to the first field with an error"
            ),
            who="daemon",
            client="web-api",
        )
        tasks.create(
            WORKSPACE,
            title="Rate-limit password reset emails",
            content="Limit reset requests to 3 per email address every 15 minutes and return `429` beyond that.",
            status="todo",
            who="daemon",
            client="web-api",
        )
        tasks.create(
            WORKSPACE,
            title="Upgrade SQLite driver and connection pool",
            content="Pin the newer driver release and verify WAL mode concurrency under load.",
            status="todo",
            who="daemon",
            client="web-api",
        )
        tasks.update(WORKSPACE, 1, pinned=True, who="daemon", client="web-api")
        chats.update(WORKSPACE, 1, pinned=True, who="daemon", client="web-api")

        queues = QueueService(database)
        queues.update(
            WORKSPACE, 1, name="Main", preset_id=default_preset.id, workflow_name="act", who="daemon", client="web-api"
        )
        queues.create(
            WORKSPACE,
            name="UI & Fixes",
            work_directory="web",
            preset_id=default_preset.id,
            workflow_name="act",
            who="daemon",
            client="web-api",
        )

        jobs = JobService(database)
        # Job #1 (Completed) and Job #2 (Failed, which auto-creates retry copy Job #3 in Queue 1)
        for task_number, workflow_result, summary in (
            (1, "ok", "Streak reminders implemented. 18 tests passed."),
            (2, "failed", "FAILED: the sign-up error did not name the email field."),
        ):
            jobs.create(
                WORKSPACE,
                task_number=task_number,
                queue_number=1,
                workflow_name="act",
                who="daemon",
                client="web-api",
            )
            if task_number == 1:
                queues.start(WORKSPACE, 1, who="daemon", client="web-api")
            job = jobs.begin_next(WORKSPACE, 1, who="scheduler", client="runtime")
            if task_number == 1:
                add_job_message(
                    database,
                    job.id,
                    "user",
                    "Add streak reminders\n\nSend a reminder email when a habit's streak is **at risk**.",
                )
                add_job_message(
                    database,
                    job.id,
                    "tool",
                    tool_json(
                        "j1_t1",
                        "read_file",
                        "src/tidepool/habits/streak.py",
                        "completed",
                        input_text='{"path": "src/tidepool/habits/streak.py"}',
                    ),
                )
                add_job_message(
                    database,
                    job.id,
                    "tool",
                    tool_json(
                        "j1_t2",
                        "run_command",
                        "pytest tests/test_streak_reminders.py",
                        "completed",
                        input_text="pytest tests/test_streak_reminders.py",
                        output_text="18 passed in 1.42s",
                    ),
                )
            else:
                add_job_message(
                    database,
                    job.id,
                    "user",
                    "Show field-level errors on sign-up\n\n"
                    "Show the error **under the field** that has the problem, not in a banner.",
                )
                add_job_message(
                    database,
                    job.id,
                    "tool",
                    tool_json(
                        "j2_t1",
                        "read_file",
                        "web/signup.js",
                        "completed",
                        input_text='{"path": "web/signup.js"}',
                    ),
                )
                add_job_message(
                    database,
                    job.id,
                    "tool",
                    tool_json(
                        "j2_t2",
                        "run_command",
                        "pytest tests/test_signup.py",
                        "failed",
                        input_text="pytest tests/test_signup.py",
                        output_text="AssertionError: 'email' not found in 'Invalid value'",
                    ),
                )
            jobs.begin_workflow(WORKSPACE, job.number)
            ok = workflow_result == "ok"
            jobs.finish(
                WORKSPACE,
                job.number,
                state="completed" if ok else "failed",
                exec_result="ok",
                workflow_result=workflow_result,
            )
            add_job_message(database, job.id, "assistant", summary)
            if not ok:
                add_job_message(database, job.id, "system", "Workflow failed. Review the assertion before retrying.")
        with contextlib.suppress(QueueConflict):
            queues.stop(WORKSPACE, 1)

        # Distinct waiting and held jobs in Queue 1 (Job #4 queued, Job #5 on_hold)
        jobs.create(WORKSPACE, task_number=3, queue_number=1, who="daemon", client="web-api")
        held = jobs.create(WORKSPACE, task_number=4, queue_number=1, who="daemon", client="web-api")
        jobs.update(WORKSPACE, held.number, state="on_hold", who="daemon", client="web-api")

        with database.transaction() as session:
            session.add(
                AuditRow(
                    created_at=now_utc(),
                    kind="agent_permission.auto_approved",
                    who="agent",
                    client="runtime",
                    detail=json.dumps(
                        {
                            "workspace": WORKSPACE,
                            "owner": "job",
                            "job": 1,
                            "rule": "Read: src/tidepool/habits/streak.py",
                            "tool": "read_file",
                            "paths": ["src/tidepool/habits/streak.py"],
                            "agent": "antigravity-cli",
                        },
                        separators=(",", ":"),
                    ),
                )
            )

        # Archived Chats for Settings -> Data -> Archive screenshot (seeded after active items)
        for archived_title in ("Migrate legacy check-in CSVs", "Draft v0.1 release checklist"):
            archived_chat = chats.create(
                WORKSPACE,
                title=archived_title,
                agent_tool_name="antigravity-cli",
                agent_config_name="Default",
                who="daemon",
                client="web-api",
            )
            chats.update(WORKSPACE, archived_chat.number, archived=True, who="daemon", client="web-api")

        for number, ok, text in (
            (
                1,
                True,
                "$ act push -W .github/workflows/checks.yml\n"
                "[Checks/test] \U0001f680  Start image=catthehacker/ubuntu:act-latest\n"
                "[Checks/test]   \u2b50 Run Main Run unit tests\n"
                "[Checks/test]   \u2705  Success - Main Run unit tests\n"
                "[Checks/test] \U0001f3c1  Job succeeded\n"
                "[exit code 0 after 41.2s]\n",
            ),
            (
                2,
                False,
                "$ act push -W .github/workflows/checks.yml\n"
                "[Checks/test] \U0001f680  Start image=catthehacker/ubuntu:act-latest\n"
                "[Checks/test]   \u2b50 Run Main Run unit tests\n"
                "| AssertionError: 'email' not found in 'Invalid value'\n"
                "[Checks/test]   \u274c  Failure - Main Run unit tests\n"
                "[Checks/test] \U0001f3c1  Job failed\n"
                "[exit code 1 after 12.8s]\n",
            ),
        ):
            directory = artifact_directory(str(work), WORKSPACE, number, create=True)
            write_text(directory, "workflow.log", text)
            write_summary(directory, {"job": number, "state": "completed" if ok else "failed"})
    finally:
        database.close()


def _fixed_times(value, work_base: str = ""):
    if isinstance(value, dict):
        return {
            key: FIXED_TIME
            if key in _FIXED_TIME_KEYS and isinstance(item, str)
            else item.replace(work_base, "/workspace")
            if key in {"work_directory", "path"} and isinstance(item, str) and work_base
            else _fixed_times(item, work_base)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_fixed_times(item, work_base) for item in value]
    return value


def _forward(port: int, method: str, target: str, body: bytes | None, content_type: str | None, work_base: str):
    """Send one request to the daemon and return (status, content type, body with fixed timestamps)."""
    headers = {"Authorization": f"Bearer {LAUNCH_TOKEN}"}
    if content_type:
        headers["Content-Type"] = content_type
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, target, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        kind = response.getheader("Content-Type") or "application/json"
        status = response.status
    finally:
        connection.close()
    if "json" in kind and data:
        payload = _fixed_times(json.loads(data), work_base)
        if (
            isinstance(payload, dict)
            and payload.get("state") == "running"
            and isinstance(payload.get("runtime"), dict)
            and payload["runtime"].get("state") == "idle"
        ):
            payload["runtime"] = {**payload["runtime"], "state": "running", "phase": "working"}
        if target == "/api/v1/capabilities" and isinstance(payload, dict) and isinstance(payload.get("features"), dict):
            payload["features"] = {**payload["features"], "docker_compose_available": True}
        data = json.dumps(payload, separators=(",", ":")).encode()
    return status, kind, data


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def log_message(self, _format, *args):
        pass


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def capture(
    output: Path,
    *,
    only: set[str] | None = None,
    review: bool = False,
    mobile: bool = False,
) -> list[Path]:
    include_review = review or mobile
    plan = SHOTS + REVIEW_SHOTS + MOBILE_REVIEW_SHOTS if include_review else SHOTS
    if only is not None:
        known = {shot[0] for shot in plan}
        unknown = sorted(only - known)
        if unknown:
            raise ValueError(f"Unknown screenshot name(s): {', '.join(unknown)}")
        selected: set[str] | None = only
    elif mobile:
        selected = {shot[0] for shot in MOBILE_REVIEW_SHOTS}
    elif review:
        selected = {shot[0] for shot in REVIEW_SHOTS + MOBILE_REVIEW_SHOTS}
    else:
        selected = None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SystemExit(
            "Playwright is required. Install requirements-dev.txt and run: python -m playwright install chromium"
        ) from exc

    output.mkdir(parents=True, exist_ok=True)
    server = _serve()
    base = f"http://127.0.0.1:{server.server_port}/"
    written = []
    scratch = tempfile.TemporaryDirectory(prefix="towaflow-screenshots-")
    home = Path(scratch.name) / "home"
    work_base = str(home / "workspace")
    seed(home)
    daemon = build(home=home, environ={"TOWAFLOW_LAUNCH_TOKEN": LAUNCH_TOKEN}, port=0)
    thread = threading.Thread(target=daemon.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not daemon.server.started:
        time.sleep(0.02)
    if not daemon.server.started:
        raise RuntimeError("The demo daemon did not start")
    seed_running(home)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(color_scheme="light", locale="en-US", timezone_id="UTC")
            page = context.new_page()
            browser_errors: list[str] = []
            page.on("pageerror", lambda error: browser_errors.append(f"page error: {error}"))
            page.on(
                "console",
                lambda message: (
                    browser_errors.append(f"console {message.type}: {message.text}")
                    if message.type == "error"
                    else None
                ),
            )

            def api_fixture(route):
                request = route.request
                parsed = urlparse(request.url)
                target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                status, kind, body = _forward(
                    daemon.info.port,
                    request.method,
                    target,
                    request.post_data_buffer,
                    request.headers.get("content-type"),
                    work_base,
                )
                route.fulfill(status=status, content_type=kind, body=body)

            page.route("**/api/v1/**", api_fixture)
            # Keep SSE open so the page never shows "The server cannot be reached."
            context.add_init_script(
                """
                window.EventSource = class {
                  constructor(url) {
                    this.url = url; this.readyState = 1; this._listeners = {};
                    setTimeout(() => (this._listeners.hello || []).forEach((fn) => fn({ data: "{}" })), 0);
                  }
                  addEventListener(name, fn) { (this._listeners[name] = this._listeners[name] || []).push(fn); }
                  close() { this.readyState = 2; }
                };
                """
            )
            # Fix "N hours ago" to two hours after FIXED_TIME.
            context.add_init_script(
                "(() => { const Real = Date, shift = Real.parse('2026-01-15T11:30:00Z') - Real.now();"
                " class Fixed extends Real { constructor(...a) { a.length ? super(...a) : super(Real.now() + shift); }"
                " static now() { return Real.now() + shift; } } window.Date = Fixed; })();"
            )
            prepared_pending = False
            for idx, shot in enumerate(plan):
                filename, fragment, width, height = shot[:4]
                click = shot[4] if len(shot) >= 5 else None
                right_width = shot[5] if len(shot) >= 6 else None
                if filename in PREPARE and (selected is None or any(s[0] in selected for s in plan[idx:])):
                    PREPARE[filename](home)
                    prepared_pending = True
                if selected is not None and filename not in selected:
                    continue
                page.keyboard.press("Escape")  # closes a window the previous shot opened
                page.set_viewport_size({"width": width, "height": height})
                target_url = base + fragment
                if page.url == target_url or page.url.startswith(target_url + "/"):
                    response = page.reload(wait_until="domcontentloaded")
                else:
                    response = page.goto(target_url, wait_until="domcontentloaded")
                    if prepared_pending:
                        response = page.reload(wait_until="domcontentloaded")
                prepared_pending = False
                if response is not None and not response.ok:
                    raise RuntimeError(f"Unable to load the screenshot page: {response.status}")
                if not page.url.startswith(base):
                    raise RuntimeError(f"Unable to load the screenshot page: {page.url}")
                page.wait_for_function("document.readyState !== 'loading'", timeout=5_000)
                try:
                    page.wait_for_function(
                        "document.querySelector('#app')?.childElementCount > 0",
                        timeout=15_000,
                    )
                except Exception as exc:
                    details = "; ".join(browser_errors) or "no browser errors captured"
                    raise RuntimeError(f"Web UI did not render for {fragment}. {details}") from exc
                with contextlib.suppress(Exception):
                    page.wait_for_load_state("networkidle", timeout=5_000)
                hide_overlays = "" if filename in SHOW_POPUPS else ".popup-notes,.toast{display:none!important}"
                page.add_style_tag(
                    content=(
                        "*,*::before,*::after{animation:none!important;"
                        "transition:none!important;caret-color:transparent!important}" + hide_overlays
                    )
                )
                page.wait_for_timeout(2000)
                if filename in ACTIONS:
                    ACTIONS[filename](page)
                if click:
                    for selector in click if isinstance(click, tuple) else (click,):
                        page.dispatch_event(selector, "click")
                        page.wait_for_timeout(1500)
                if right_width:
                    page.evaluate(
                        "(w) => { localStorage.setItem('towaflow.right.width', '352');"
                        " document.documentElement.style.setProperty('--right-w', w); }",
                        right_width,
                    )
                    page.wait_for_timeout(200)
                page.evaluate("document.activeElement && document.activeElement.blur()")
                target = output / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                if filename in CLIPS:
                    sels, pad = CLIPS[filename]
                    page.screenshot(path=str(target), clip=_compute_clip(page, sels, pad))
                else:
                    page.screenshot(path=str(target), full_page=True)
                written.append(target)
                page.evaluate("() => { sessionStorage.clear(); localStorage.clear(); }")
                if right_width:
                    page.evaluate(
                        "() => { localStorage.removeItem('towaflow.right.width');"
                        " document.documentElement.style.removeProperty('--right-w'); }"
                    )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        daemon.server.should_exit = True
        thread.join(timeout=10)
        daemon.close()
        scratch.cleanup()
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="output directory (defaults to docs/img, or a temporary directory with --review)",
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="capture UI visual-review shots (desktop + mobile/) into a temporary directory",
    )
    parser.add_argument(
        "--mobile",
        action="store_true",
        help="capture mobile (390x844) visual-review shots into <output>/mobile/ (implies --review output dir)",
    )
    parser.add_argument(
        "--list", action="store_true", help="list deterministic screenshot names without launching a browser"
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="FILENAME",
        help="capture only the named screenshot(s); repeat or pass comma-separated names",
    )
    args = parser.parse_args()
    if args.list:
        if args.mobile:
            shots = MOBILE_REVIEW_SHOTS
        elif args.review:
            shots = REVIEW_SHOTS + MOBILE_REVIEW_SHOTS
        else:
            shots = SHOTS
        for shot in shots:
            name, route, width, height = shot[:4]
            print(f"{name}\t{width}x{height}\t{route}")
        return 0
    only: set[str] | None = None
    if args.only:
        only = {item.strip() for raw in args.only for item in raw.split(",") if item.strip()}
    use_review_dir = args.review or args.mobile
    output = args.output if args.output is not None else (DEFAULT_REVIEW_OUTPUT if use_review_dir else DEFAULT_OUTPUT)
    for path in capture(output, only=only, review=args.review, mobile=args.mobile):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
