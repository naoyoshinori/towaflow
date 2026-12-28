"""Creation and version validation for v1 Databases."""

from __future__ import annotations

from sqlalchemy import insert
import json
import os
from pathlib import Path

from sqlalchemy import create_engine as sqlalchemy_create_engine, event, select, text
from sqlalchemy.engine import Engine

from ..infra.clock import now_utc
from .seeds import SEED_AGENT_TOOLS, SEED_KNOWLEDGE, SEED_PRESETS, seed_container_profiles
from .models import DatabaseError
from .tables import (
    AgentPresetInstructionRow,
    AgentPresetRow,
    AgentToolRow,
    Base,
    ContainerProfileRow,
    KnowledgeRow,
)

SCHEMA_VERSION = 1


def _configure_sqlite(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys = ON")
    cursor.execute("PRAGMA journal_mode = WAL")
    cursor.execute("PRAGMA synchronous = NORMAL")
    cursor.execute("PRAGMA temp_store = MEMORY")
    cursor.execute("PRAGMA cache_size = -16000")
    cursor.execute("PRAGMA busy_timeout = 20000")
    cursor.close()


def _manual_transactions(dbapi_connection, _connection_record) -> None:
    # The sqlite3 module would start a transaction only before the first write, so a state read before it is not
    # protected. With this off, the transaction is begun by `_begin` below, at the moment SQLAlchemy begins it.
    dbapi_connection.isolation_level = None


def _begin(connection) -> None:
    """A write transaction (`write=True`, see `Database.transaction`) takes the database's write lock right away, so
    whatever it reads first cannot be changed by another writer before it writes: check-then-update is one step."""
    write = connection.get_execution_options().get("write", False)
    connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")


def create_engine(path: str | Path) -> Engine:
    """Return a v1 SQLite engine with foreign keys, WAL mode, busy timeout and explicit transactions."""
    target = Path(path)
    engine = sqlalchemy_create_engine(f"sqlite:///{target}", future=True, connect_args={"timeout": 20.0})
    event.listen(engine, "connect", _manual_transactions)
    event.listen(engine, "connect", _configure_sqlite)
    event.listen(engine, "begin", _begin)
    return engine


def create_database(path: str | Path) -> None:
    """Create an empty v1 Database and set its SQLite user version."""
    target = Path(path)
    if target.exists():
        raise DatabaseError(f"database already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    engine = create_engine(target)
    now = now_utc()
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            agent_tool_by_name: dict[str, int] = {}
            if SEED_AGENT_TOOLS:
                connection.execute(
                    insert(AgentToolRow),
                    [
                        {
                            "name": name,
                            "display_name": display_name,
                            "type": tool_type,
                            "config": json.dumps(config, ensure_ascii=False),
                            "version": 1,
                            "created_at": now,
                            "updated_at": now,
                        }
                        for name, display_name, tool_type, config in SEED_AGENT_TOOLS
                    ],
                )
                agent_tool_by_name = {
                    row.name: row.id
                    for row in connection.execute(select(AgentToolRow.__table__.c.id, AgentToolRow.__table__.c.name))
                }
            seed_rows = [
                {
                    "type": item_type,
                    "title": title,
                    "content": body,
                    "pinned_at": None,
                    "pin_order": None,
                    "favorited_at": now if favorite else None,
                    "archived": 0,
                    "version": 1,
                    "created_at": now,
                    "updated_at": now,
                }
                for item_type, title, body, favorite in SEED_KNOWLEDGE
                if body.strip()
            ]
            if seed_rows:
                connection.execute(insert(KnowledgeRow), seed_rows)
                by_title = {
                    row.title: row.id
                    for row in connection.execute(select(KnowledgeRow.__table__.c.id, KnowledgeRow.__table__.c.title))
                }
                preset_rows = [
                    {
                        "name": preset_name,
                        "agent_tool_id": agent_tool_by_name.get(tool_name) if tool_name else None,
                        "agent_tool_name_snapshot": (
                            tool_name if tool_name and tool_name in agent_tool_by_name else None
                        ),
                        "agent_config_name": (config_name if tool_name and tool_name in agent_tool_by_name else None),
                        "sort_order": order,
                        "created_at": now,
                        "updated_at": now,
                    }
                    for order, (preset_name, _titles, tool_name, config_name) in enumerate(SEED_PRESETS)
                ]
                if preset_rows:
                    connection.execute(insert(AgentPresetRow), preset_rows)
                    preset_by_name = {
                        row.name: row.id
                        for row in connection.execute(
                            select(AgentPresetRow.__table__.c.id, AgentPresetRow.__table__.c.name)
                        )
                    }
                    link_rows = [
                        {
                            "preset_id": preset_by_name[preset_name],
                            "position": pos,
                            "knowledge_id": by_title[inst_title],
                        }
                        for preset_name, inst_titles, _tool_name, _config_name in SEED_PRESETS
                        if preset_name in preset_by_name
                        for pos, inst_title in enumerate(inst_titles)
                        if inst_title in by_title
                    ]
                    if link_rows:
                        connection.execute(insert(AgentPresetInstructionRow), link_rows)
            profiles = seed_container_profiles()
            if profiles:
                connection.execute(
                    insert(ContainerProfileRow),
                    [
                        {
                            "name": name,
                            "display_name": display_name,
                            "service": service,
                            "compose_yaml": compose_yaml,
                            "probe_result": None,
                            "version": 1,
                            "created_at": now,
                            "updated_at": now,
                        }
                        for name, display_name, service, compose_yaml in profiles
                    ],
                )
            connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
    except BaseException:
        engine.dispose()
        target.unlink(missing_ok=True)
        raise
    engine.dispose()


def check_database(path: str | Path) -> None:
    """Accept only an existing Database with the exact v1 schema version."""
    target = Path(path)
    if not target.exists():
        raise DatabaseError(f"database not found: {target}")
    engine = create_engine(target)
    try:
        with engine.connect() as connection:
            version = connection.execute(text("PRAGMA user_version")).scalar_one()
        if version != SCHEMA_VERSION:
            raise DatabaseError(
                f"incompatible database schema {version}; expected {SCHEMA_VERSION}. "
                "Databases with an incompatible schema version are not migrated automatically; recreate the Database."
            )
    finally:
        engine.dispose()
