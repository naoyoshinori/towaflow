"""Atomic initialization of the approved v1 TowaFlow home."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import select

from .config.runtime import load_runtime_config
from .database import Database
from .database.core import create_database
from .database.seeds import SEED_DEFAULT_CONTAINER_PROFILE_NAME
from .database.tables import AgentPresetRow, QueueRow, WorkspaceRow
from .services.workspaces import WorkspaceService
import contextlib

DEFAULT_CONFIG = """\
# TowaFlow configuration. docs/configuration.md describes every key.
# Unknown sections and keys are errors. Relative paths in this file resolve from $TOWAFLOW_HOME (no ~ expansion).
# Comment out optional keys to disable them; leaving a key uncommented with an empty array or string is an error.
# `towaflow start` accepts `--host` and `--port` overrides; `towaflow restart` always loads this file.

[daemon]
# Address and port of the Web UI and API. Port 0 selects a free port.
host = "127.0.0.1"
port = 8765

# Host names, domain names, or IP addresses (with optional :port) people use to reach TowaFlow.
allowed_hosts = ["localhost", "127.0.0.1", "[::1]"]

# Optional client addresses or CIDRs that may connect (uncomment to enable).
# allow_from = ["192.168.1.0/24"]

# Optional reverse proxy addresses or CIDRs; setting this trusts X-Forwarded-Proto from them.
# proxy_from = ["127.0.0.1", "::1"]

# Optional direct HTTPS certificate and private key (PEM). Uncomment both together to enable HTTPS.
# tls_cert = "cert.pem"
# tls_key = "key.pem"

[security]
# Browser session limits: lifetime in hours (1 to 720) and idle time in minutes (5 to 1440).
session_lifetime_hours = 12
session_idle_minutes = 60

# Subprocess environment policy: "allowlist" (default) or "inherit".
env_policy = "allowlist"

# Additional parent environment variables passed through when env_policy = "allowlist" (uncomment to enable).
# pass_env = ["OPENAI_API_KEY"]

[logging]
# DEBUG, INFO, WARNING or ERROR. This applies to daemon.log.
level = "INFO"
# The size in MiB (1 to 1024) at which daemon.log rotates, and how many old files to keep (0 turns rotation off).
max_file_mib = 20
backup_count = 5

[ui]
# Set enabled = false for headless API-only mode.
enabled = true

# Optional custom static Web UI directory (uncomment to enable; overridden by TOWAFLOW_WEB_UI_DIR).
# directory = "web"

# Optional external origins (scheme://host[:port], no wildcard) allowed via CORS for /api/v1/*.
# allowed_origins = ["http://localhost:5173"]
"""


def initialize_home(home: str | Path) -> tuple[Path, Path, bool]:
    """Create config.toml, a new v1 database, and the default workspace atomically."""
    state_dir = Path(home).expanduser().resolve()
    config_path = state_dir / "config.toml"
    database_path = state_dir / "towaflow.db"
    if database_path.exists():
        raise FileExistsError(f"database already exists: {database_path}")

    made_dir = not state_dir.exists()
    wrote_config = False
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        if config_path.exists():
            load_runtime_config(home=config_path.parent, environ={})
        else:
            descriptor = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(DEFAULT_CONFIG)
            wrote_config = True
            load_runtime_config(home=config_path.parent, environ={})
        create_database(database_path)
        with Database(database_path) as database:
            WorkspaceService(database).create(
                name="default",
                display_name="Default",
                work_directory=None,
                execution_mode="docker",
                container_profile_name=SEED_DEFAULT_CONTAINER_PROFILE_NAME,
            )
            with database.transaction() as session:
                task_preset = session.scalar(select(AgentPresetRow).where(AgentPresetRow.name == "Task"))
                if task_preset is not None:
                    default_queue = session.scalar(
                        select(QueueRow)
                        .join(WorkspaceRow, WorkspaceRow.id == QueueRow.workspace_id)
                        .where(WorkspaceRow.name == "default", QueueRow.number == 1)
                    )
                    if default_queue is not None:
                        default_queue.preset_id = task_preset.id
    except BaseException:
        database_path.unlink(missing_ok=True)
        if wrote_config:
            config_path.unlink(missing_ok=True)
        if made_dir:
            with contextlib.suppress(OSError):
                state_dir.rmdir()
        raise
    return database_path, config_path, wrote_config
