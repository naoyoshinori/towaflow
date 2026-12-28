"""Unit tests for the Idempotency-Key store: reserve, complete, release, pruning and recovery."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import select

from towaflow.database import Database
from towaflow.database.tables import IdempotencyKeyRow
from towaflow.services.idempotency import IdempotencyConflict, IdempotencyInProgress, IdempotencyService

pytestmark = pytest.mark.domain_platform

SCOPE = ("daemon", "POST", "/api/v1/workspaces/w/tasks")


class IdempotencyStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        self.store = IdempotencyService(self.database)

    def rows(self) -> list[tuple]:
        """(status, request_hash, status_code, response_body) of every stored key."""
        with self.database.read() as session:
            return [
                (row.status, row.request_hash, row.status_code, row.response_body)
                for row in session.scalars(select(IdempotencyKeyRow))
            ]

    def test_a_second_request_with_the_key_is_refused_while_the_first_runs(self) -> None:
        self.assertIsNone(self.store.reserve(*SCOPE, "k", "h1"))
        with self.assertRaises(IdempotencyInProgress):
            self.store.reserve(*SCOPE, "k", "h1")

    def test_a_completed_key_replays_its_response_and_refuses_another_payload(self) -> None:
        self.store.reserve(*SCOPE, "k", "h1")
        self.store.complete(*SCOPE, "k", 201, '{"number": 1}')
        self.assertEqual(self.store.reserve(*SCOPE, "k", "h1"), (201, '{"number": 1}'))
        with self.assertRaises(IdempotencyConflict) as raised:
            self.store.reserve(*SCOPE, "k", "h2")
        self.assertNotIsInstance(raised.exception, IdempotencyInProgress)

    def test_a_released_key_can_be_reserved_again_but_a_completed_one_is_kept(self) -> None:
        self.store.reserve(*SCOPE, "k", "h1")
        self.store.release(*SCOPE, "k")
        self.assertEqual(self.rows(), [])
        self.assertIsNone(self.store.reserve(*SCOPE, "k", "h1"))
        self.store.complete(*SCOPE, "k", 201, "{}")
        self.store.release(*SCOPE, "k")
        self.assertEqual([row[0] for row in self.rows()], ["completed"])

    def test_an_expired_key_is_overwritten_by_a_new_reservation(self) -> None:
        store = IdempotencyService(self.database, ttl_seconds=-1)
        store.reserve(*SCOPE, "k", "h1")
        store.complete(*SCOPE, "k", 201, "{}")
        self.assertIsNone(self.store.reserve(*SCOPE, "k", "h2"))
        self.assertEqual(self.rows(), [("in_progress", "h2", None, None)])

    def test_pruning_removes_expired_keys_and_recovery_also_clears_reservations(self) -> None:
        expired = IdempotencyService(self.database, ttl_seconds=-1)
        expired.reserve(*SCOPE, "old", "h")
        expired.complete(*SCOPE, "old", 201, "{}")
        self.store.reserve(*SCOPE, "live", "h")
        self.store.complete(*SCOPE, "live", 201, "{}")
        self.store.reserve(*SCOPE, "running", "h")
        self.assertEqual(self.store.prune_expired(), 1)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.store.recover(), 1)
        self.assertEqual([row[0] for row in self.rows()], ["completed"])


if __name__ == "__main__":
    unittest.main()
