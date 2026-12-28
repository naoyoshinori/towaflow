"""Regression tests for Batch 6 (0117): cursor pagination & list parameter validation."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from towaflow.app import create_app
from towaflow.database import Database
from towaflow.database.tables import WorkspaceRow
from towaflow.initialize import initialize_home
from towaflow.services.knowledge import KnowledgeError, KnowledgeService
from towaflow.services.permission_rules import search_rules
from towaflow.services.tokens import TokenService
from towaflow.services.workspace_validation import WorkspaceError
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform


class CursorPaginationAndValidationFixesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "towaflow.db"
        initialize_home(self.root)
        self.ws_dir = self.root / "ws"
        self.ws_dir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_client(self) -> tuple[TestClient, dict[str, str]]:
        app = create_app(home=self.root)
        client = TestClient(app)
        token = TokenService(Database(self.db_path)).create(name="test", role="admin").secret
        headers = {"Authorization": f"Bearer {token}"}
        return client, headers

    def test_list_chats_omits_next_cursor_when_pinned_is_not_false(self):
        client, headers = self._make_client()
        try:
            resp = client.post(
                "/api/v1/workspaces",
                headers=headers,
                json={"name": "ws1", "display_name": "WS 1", "work_directory": str(self.ws_dir)},
            )
            self.assertEqual(resp.status_code, 201)

            # Create 3 chats, pin all 3, and create 3 unpinned chats.
            for idx in range(3):
                c = client.post("/api/v1/workspaces/ws1/chats", headers=headers, json={"title": f"Pinned {idx}"}).json()
                client.patch(
                    f"/api/v1/workspaces/ws1/chats/{c['number']}",
                    headers=headers,
                    json={"pinned": True},
                )
            for idx in range(3):
                client.post("/api/v1/workspaces/ws1/chats", headers=headers, json={"title": f"Plain {idx}"})

            # pinned=None: has_more=True, but next_cursor MUST be None because cursor requires pinned=false.
            r_all = client.get("/api/v1/workspaces/ws1/chats?limit=2", headers=headers)
            self.assertEqual(r_all.status_code, 200)
            body_all = r_all.json()
            self.assertTrue(body_all["page_info"]["has_more"])
            self.assertIsNone(body_all["page_info"]["next_cursor"])

            # pinned=true: has_more=True, but next_cursor MUST be None.
            r_pin = client.get("/api/v1/workspaces/ws1/chats?pinned=true&limit=2", headers=headers)
            self.assertEqual(r_pin.status_code, 200)
            body_pin = r_pin.json()
            self.assertTrue(body_pin["page_info"]["has_more"])
            self.assertIsNone(body_pin["page_info"]["next_cursor"])

            # pinned=false: emits usable next_cursor that pages through all 3 unpinned chats cleanly.
            seen = []
            cursor = None
            while True:
                url = "/api/v1/workspaces/ws1/chats?pinned=false&limit=2" + (f"&cursor={cursor}" if cursor else "")
                r = client.get(url, headers=headers)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                seen.extend(item["title"] for item in body["items"])
                if not body["page_info"]["has_more"]:
                    self.assertIsNone(body["page_info"]["next_cursor"])
                    break
                cursor = body["page_info"]["next_cursor"]
                self.assertIsNotNone(cursor)
            self.assertEqual(len(seen), 3)
            self.assertEqual(len(set(seen)), 3)
        finally:
            client.close()

    def test_knowledge_cursor_pages_pinned_and_unpinned_without_gaps_or_duplicates(self):
        client, headers = self._make_client()
        try:
            tag = "kpage"
            # Create 3 pinned items first (older updated_at than unpinned items!)
            p_ids = []
            for idx in range(3):
                r = client.post(
                    "/api/v1/knowledge",
                    headers=headers,
                    json={"type": "note", "title": f"{tag}-P{idx}", "content": "body", "pinned": True},
                )
                self.assertEqual(r.status_code, 201)
                p_ids.append(r.json()["id"])

            # Create 2 unpinned items afterwards (newer updated_at than pinned items)
            u_ids = []
            for idx in range(2):
                r = client.post(
                    "/api/v1/knowledge",
                    headers=headers,
                    json={"type": "note", "title": f"{tag}-U{idx}", "content": "body", "pinned": False},
                )
                self.assertEqual(r.status_code, 201)
                u_ids.append(r.json()["id"])

            # 1) pinned=None, limit=2: must traverse [P0, P1], [P2, U1], [U0] with zero gaps/duplicates.
            seen_all = []
            cursor = None
            first_pinned_cursor = None
            first_unpinned_cursor = None
            while True:
                url = f"/api/v1/knowledge?q={tag}&limit=2" + (f"&cursor={cursor}" if cursor else "")
                r = client.get(url, headers=headers)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                seen_all.extend(item["title"] for item in body["items"])
                if not body["page_info"]["has_more"]:
                    self.assertIsNone(body["page_info"]["next_cursor"])
                    break
                cursor = body["page_info"]["next_cursor"]
                self.assertIsNotNone(cursor)
                if first_pinned_cursor is None:
                    first_pinned_cursor = cursor
                else:
                    first_unpinned_cursor = cursor

            self.assertEqual(seen_all, [f"{tag}-P0", f"{tag}-P1", f"{tag}-P2", f"{tag}-U1", f"{tag}-U0"])

            # 2) pinned=true, limit=2: must traverse [P0, P1], [P2] without returning empty on page 2.
            seen_pin = []
            cursor = None
            while True:
                url = f"/api/v1/knowledge?q={tag}&pinned=true&limit=2" + (f"&cursor={cursor}" if cursor else "")
                r = client.get(url, headers=headers)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                seen_pin.extend(item["title"] for item in body["items"])
                if not body["page_info"]["has_more"]:
                    self.assertIsNone(body["page_info"]["next_cursor"])
                    break
                cursor = body["page_info"]["next_cursor"]
                self.assertIsNotNone(cursor)
            self.assertEqual(seen_pin, [f"{tag}-P0", f"{tag}-P1", f"{tag}-P2"])

            # 3) Mismatched cursor section vs pinned filter returns HTTP 400.
            self.assertIsNotNone(first_pinned_cursor)
            self.assertIsNotNone(first_unpinned_cursor)
            r_bad1 = client.get(f"/api/v1/knowledge?pinned=false&cursor={first_pinned_cursor}", headers=headers)
            self.assertEqual(r_bad1.status_code, 400)
            r_bad2 = client.get(f"/api/v1/knowledge?pinned=true&cursor={first_unpinned_cursor}", headers=headers)
            self.assertEqual(r_bad2.status_code, 400)
        finally:
            client.close()

    def test_knowledge_service_validates_limit_and_normalizes_before_updated_at(self):
        db = Database(self.db_path)
        svc = KnowledgeService(db)
        k1 = svc.create(type="note", title="knorm-1", content="a")
        k2 = svc.create(type="note", title="knorm-2", content="b")

        for bad_limit in (0, -1, 501, True, False):
            with self.assertRaises(KnowledgeError):
                svc.list(limit=bad_limit)

        with self.assertRaises(KnowledgeError):
            svc.list(before_updated_at="not-a-timestamp", before_id=k2.id)

        # Convert k2.updated_at from UTC to +09:00 offset; service must normalize and filter correctly.
        utc_dt = datetime.fromisoformat(k2.updated_at.replace("Z", "+00:00"))
        jst_str = utc_dt.astimezone(timezone(timedelta(hours=9))).isoformat()
        items = svc.list(q="knorm-", before_updated_at=jst_str, before_id=k2.id)
        self.assertEqual([item.id for item in items], [k1.id])

    def test_permission_rules_search_validates_page_and_page_size_bounds(self):
        db = Database(self.db_path)
        ws = WorkspaceService(db).create(name="ws-perm", display_name="WS Perm", work_directory=str(self.ws_dir))

        with db.read() as session:
            ws_row = session.query(WorkspaceRow).filter_by(name=ws.name).one()
            for bad_page in (0, -1, True, False):
                with self.assertRaises(WorkspaceError):
                    search_rules(session, ws_row.id, page=bad_page)
            for bad_size in (0, -5, 501, True, False):
                with self.assertRaises(WorkspaceError):
                    search_rules(session, ws_row.id, page_size=bad_size)
            valid = search_rules(session, ws_row.id, page=1, page_size=10)
            self.assertGreaterEqual(valid.total, 0)


if __name__ == "__main__":
    unittest.main()
