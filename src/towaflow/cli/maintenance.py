"""``towaflow init`` and ``doctor``."""

from __future__ import annotations

import argparse

from ..config.runtime import RuntimeConfigError, load_runtime_config
from ..initialize import initialize_home
from ..infra.network import NetworkError, validate_listener
from sqlalchemy import text

from ..database import Database
from .common import CliError, default_home


def cmd_init(args: argparse.Namespace) -> int:
    """Create an approved v1 Database and its minimal configuration."""
    del args
    state_dir = default_home()
    database_path = state_dir / "towaflow.db"
    config_path = state_dir / "config.toml"
    if database_path.exists():
        print("TowaFlow is already initialised")
        print()
        print("Database")
        print(f"  Path: {database_path}")
        print()
        print("No changes made.")
        return 0
    try:
        database_path, config_path, wrote_config = initialize_home(database_path.parent)
    except (RuntimeConfigError, FileExistsError) as exc:
        raise CliError(str(exc)) from exc

    print("TowaFlow initialised")
    print()
    print("Database")
    print(f"  Path: {database_path}")
    print()
    print("Configuration")
    print(f"  {'Created' if wrote_config else 'Kept'}: {config_path}")
    print()
    print("Next step")
    print("  towaflow start")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check installation configuration and Database SQLite integrity."""
    del args
    home = default_home()
    checks: list[tuple[str, str | None]] = []

    try:
        cfg = load_runtime_config(home=home)
        validate_listener(
            cfg.daemon.host,
            allowed_hosts=cfg.daemon.allowed_hosts,
            allow_from=cfg.daemon.allow_from,
            proxy_from=cfg.daemon.proxy_from,
        )
        checks.append(("configuration", None))
    except (RuntimeConfigError, NetworkError) as exc:
        checks.append(("configuration", str(exc)))

    database = None
    try:
        database = Database(home / "towaflow.db")
        with database.read() as session:
            result = session.execute(text("PRAGMA integrity_check")).scalar_one()
        checks.append(("database integrity", None if result == "ok" else str(result)))
    except Exception as exc:
        checks.append(("database integrity", str(exc)))
    finally:
        if database is not None:
            database.close()

    print("TowaFlow doctor")
    print()
    print("Home")
    print(f"  Path: {home}")
    print()
    print("Checks")
    problems = 0
    for name, error in checks:
        if error is None:
            print(f"  [ok  ] {name}")
        else:
            problems += 1
            print(f"  [FAIL] {name}: {error}")
    print()
    if problems:
        print(f"{problems} problem(s) found.")
        return 1
    print("No problems found.")
    return 0
