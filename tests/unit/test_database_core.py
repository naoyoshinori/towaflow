from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from towaflow.database import Database
from towaflow.database.core import SCHEMA_VERSION, check_database, create_database
from towaflow.database.models import DatabaseError
from towaflow.database.tables import WorkspaceRow
from towaflow.infra.clock import now_utc
from towaflow.orchestration.notifier import ChangeNotifier
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform


class DatabaseCoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "towaflow.db"

    def tearDown(self):
        self.temporary.cleanup()

    def test_a_new_database_carries_the_current_schema_version_and_passes_its_own_check(self):
        create_database(self.path)
        with closing(sqlite3.connect(self.path)) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(journal_mode.lower(), "wal")
        check_database(self.path)

    def test_create_refuses_existing_path(self):
        self.path.touch()
        with self.assertRaisesRegex(DatabaseError, "already exists"):
            create_database(self.path)

    def test_check_refuses_missing_path(self):
        with self.assertRaisesRegex(DatabaseError, "not found"):
            check_database(self.path)

    def test_mismatched_schema_version_is_rejected_without_modification(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA user_version = 0")
            connection.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(DatabaseError, "not migrated"):
            check_database(self.path)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(
                connection.execute("SELECT name FROM sqlite_master WHERE name='legacy'").fetchone()[0], "legacy"
            )

    def test_newer_schema_is_rejected(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with self.assertRaisesRegex(DatabaseError, "incompatible"):
            check_database(self.path)


def workspace_row(name):
    return WorkspaceRow(name=name, display_name=name.title(), work_directory=None, created_at=now_utc())


class DatabaseHookIsolationTests(unittest.TestCase):
    """The transaction hooks belong to the Database that registered them."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.first = self.open("first.db")
        self.second = self.open("second.db")

    def open(self, name):
        from towaflow.services.database_hooks import install_database_hooks

        database = Database.create(Path(self.temporary.name) / name)
        self.addCleanup(database.close)
        install_database_hooks(database, notifier=ChangeNotifier())
        return database

    def test_a_write_to_one_database_publishes_nothing_on_the_notifier_of_the_other(self):
        published = {"first": [], "second": []}
        for label, database in (("first", self.first), ("second", self.second)):
            database.notifier.publish = lambda *args, label=label: published[label].append(args)

        WorkspaceService(self.second).create(name="alpha", display_name="Alpha")

        self.assertEqual(published["first"], [])
        self.assertTrue(published["second"])

    def test_a_session_outside_the_databases_runs_no_hook(self):
        with self.first.transaction() as session:
            session.add(workspace_row("inside"))
            session.flush()
            self.assertIn("touched", session.info)  # the Database's own hooks ran

        with Session(self.first._engine) as session, session.begin():
            session.add(workspace_row("outside"))
            session.flush()
            self.assertNotIn("touched", session.info)

    def test_each_database_remembers_only_what_its_own_sessions_changed(self):
        with self.first.transaction() as one, self.second.transaction() as two:
            one.add(workspace_row("one"))
            one.flush()
            two.flush()
            self.assertEqual(len(one.info["touched"]), 1)
            self.assertNotIn("touched", two.info)
