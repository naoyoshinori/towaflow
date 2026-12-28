"""Unit tests for Batch 0125: record_audit unification, TokenService N+1 fix, safe_io, and O(1) TurnCredentials."""

from __future__ import annotations

import errno
import os
import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import event, select

from towaflow.database import Database
from towaflow.database.tables import AuditRow
from towaflow.execution.turn_credentials import SessionGrant, TurnCredentials
from towaflow.infra.safe_io import open_nofollow, parse_ascii_uint
from towaflow.initialize import initialize_home
from towaflow.services.audit import record_audit
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_platform, pytest.mark.domain_agent_acl]


class QualityHardening0125Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.workspaces = WorkspaceService(self.db)
        self.tokens = TokenService(self.db)

    def test_record_audit_and_token_service_preserve_utf8_json(self) -> None:
        with self.db.transaction() as session:
            record_audit(session, "custom.event", "tester", "unit", {"label": "日本語ログ"})
        self.tokens.create(name="tok-jp", role="admin", who="管理者", client="unit")

        with self.db.read() as session:
            details = [r.detail for r in session.scalars(select(AuditRow).order_by(AuditRow.id))]
        self.assertTrue(any("日本語ログ" in d and "\\u" not in d for d in details))
        self.assertTrue(any('"name":"tok-jp"' in d for d in details))

    def test_token_service_list_has_constant_query_count_without_n_plus_one(self) -> None:
        # Create 8 workspaces and 8 workspace-scoped tokens.
        ws_names = []
        for idx in range(8):
            wdir = self.root / f"ws{idx}"
            wdir.mkdir()
            ws = self.workspaces.create(name=f"ws{idx}", display_name=f"WS {idx}", work_directory=str(wdir))
            ws_names.append(ws.name)

        for idx in range(8):
            self.tokens.create(
                name=f"tok-{idx}",
                role="user",
                workspaces=[ws_names[idx], ws_names[(idx + 1) % len(ws_names)]],
            )

        queries: list[str] = []

        def _count(_conn, _cursor, statement, _params, _context, _executemany):
            queries.append(statement)

        event.listen(self.db._engine, "before_cursor_execute", _count)
        try:
            items = self.tokens.list()
        finally:
            event.remove(self.db._engine, "before_cursor_execute", _count)

        self.assertEqual(len(items), 8)
        for idx, item in enumerate(sorted(items, key=lambda t: t.name)):
            self.assertEqual(set(item.workspaces), {ws_names[idx], ws_names[(idx + 1) % len(ws_names)]})
        # Constant queries: 1 for ApiTokenRow + 1 selectinload(workspace_rows) + 1 batch WorkspaceRow lookup.
        self.assertLessEqual(len(queries), 4, f"Expected constant queries, got {len(queries)}: {queries}")

    def test_parse_ascii_uint_strictly_accepts_ascii_digits_only(self) -> None:
        self.assertEqual(parse_ascii_uint("0"), 0)
        self.assertEqual(parse_ascii_uint("42"), 42)
        self.assertEqual(parse_ascii_uint("52428800"), 52428800)
        for bad in (None, "", " ", "-1", "+1", "1 ", " 1", "²", "١٢", "12a", "1.0"):
            self.assertIsNone(parse_ascii_uint(bad), f"Expected None for {bad!r}")

    def test_open_nofollow_opens_regular_file_and_rejects_symlink(self) -> None:
        real = self.root / "real.txt"
        real.write_text("ok", encoding="utf-8")
        link = self.root / "link.txt"
        os.symlink(real, link)

        fd = open_nofollow(real, os.O_RDONLY)
        try:
            self.assertEqual(os.read(fd, 16), b"ok")
        finally:
            os.close(fd)

        if hasattr(os, "O_NOFOLLOW"):
            with self.assertRaises(OSError) as caught:
                open_nofollow(link, os.O_RDONLY)
            self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_turn_credentials_o1_digest_lookup_issue_find_revoke(self) -> None:
        creds = TurnCredentials()
        grant_a = SessionGrant()
        grant_b = object()

        secret_a = creds.issue(grant_a)
        secret_b = creds.issue(grant_b)

        # Raw secrets are not stored directly as dictionary keys.
        self.assertNotIn(secret_a, creds._grants)
        self.assertNotIn(secret_b, creds._grants)

        self.assertIs(creds.find(secret_a), grant_a)
        self.assertIs(creds.find(secret_b), grant_b)
        self.assertIsNone(creds.find("invalid-secret"))

        creds.revoke(secret_a)
        self.assertIsNone(creds.find(secret_a))
        self.assertIs(creds.find(secret_b), grant_b)


if __name__ == "__main__":
    unittest.main()
