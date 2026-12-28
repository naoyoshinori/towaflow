"""Tests for PR 5: Knowledge-unified Instructions, default_role auto-linking, ON DELETE SET NULL, and pin ordering."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from towaflow.app import create_app
from towaflow.database.core import create_database
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_catalog


class Pr5KnowledgeInstructionsAndPinsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work_dir = self.root / "repo"
        self.work_dir.mkdir()
        create_database(self.home / "towaflow.db")
        self.app = create_app(home=self.home)
        self.client = TestClient(self.app)
        WorkspaceService(self.app.state.database).create(
            name="demo", display_name="Demo", work_directory=str(self.work_dir)
        )
        token = TokenService(self.app.state.database).create(
            name="admin",
            role="admin",
            workspaces=["*"],
        )
        self.headers = {"Authorization": f"Bearer {token.secret}"}

    def tearDown(self) -> None:
        self.app.state.chat_agent.request_shutdown()
        self.app.state.chat_agent.wait_idle(timeout=5)
        self.app.state.acp_pool.request_shutdown()
        self.app.state.acp_pool.wait_for_shutdown(time.monotonic() + 5)
        self._tmp.cleanup()

    def test_seeded_instructions_exist_and_workspace_instructions_endpoint_is_removed(self) -> None:
        # 1. Seeded initial preset & favorite instruction items exist in Knowledge without default_role
        preset_res = self.client.get("/api/v1/knowledge?type=preset&limit=50", headers=self.headers)
        self.assertEqual(preset_res.status_code, 200, preset_res.text)
        self.assertEqual(
            {item["title"] for item in preset_res.json()["items"]},
            {
                "Chat Instructions",
                "Task Instructions",
                "Task Review Instructions",
                "Artifact Review Instructions",
            },
        )
        list_res = self.client.get("/api/v1/knowledge?type=instruction&limit=50", headers=self.headers)
        self.assertEqual(list_res.status_code, 200, list_res.text)
        self.assertEqual(
            {item["title"] for item in list_res.json()["items"]},
            {"Task Generation Instructions", "Retrospective Instructions"},
        )
        fav_res = self.client.get("/api/v1/knowledge?favorite=true&limit=50", headers=self.headers)
        self.assertEqual(fav_res.status_code, 200, fav_res.text)
        self.assertEqual(
            {item["title"] for item in fav_res.json()["items"]},
            {"Task Generation Instructions", "Retrospective Instructions"},
        )
        for item in [*preset_res.json()["items"], *list_res.json()["items"]]:
            self.assertNotIn("default_role", item)
            self.assertNotIn("linked_workspace_count", item)
            self.assertTrue(item["excerpt"].strip())

        # 2. Old /workspaces/{name}/instructions endpoint is removed (404)
        inst_res = self.client.get("/api/v1/workspaces/demo/instructions", headers=self.headers)
        self.assertEqual(inst_res.status_code, 404)

        # 3. Any instruction Knowledge item can freely change type to note and retains its favorite state
        first_id = list_res.json()["items"][0]["id"]
        move_res = self.client.patch(
            f"/api/v1/knowledge/{first_id}",
            headers=self.headers,
            json={"type": "note"},
        )
        self.assertEqual(move_res.status_code, 200, move_res.text)
        self.assertEqual(move_res.json()["type"], "note")
        self.assertIsNotNone(move_res.json()["favorited_at"])

        # 4. Favoriting/unfavoriting a note is allowed in the open backend
        unfav = self.client.patch(f"/api/v1/knowledge/{first_id}", headers=self.headers, json={"favorite": False})
        self.assertEqual(unfav.status_code, 200, unfav.text)
        self.assertIsNone(unfav.json()["favorited_at"])
        refav = self.client.patch(f"/api/v1/knowledge/{first_id}", headers=self.headers, json={"favorite": True})
        self.assertEqual(refav.status_code, 200, refav.text)
        self.assertIsNotNone(refav.json()["favorited_at"])

    def test_knowledge_pin_and_drag_reorder(self) -> None:
        ids = []
        for label in ("Note A", "Note B", "Note C"):
            res = self.client.post(
                "/api/v1/knowledge",
                headers=self.headers,
                json={"type": "note", "title": label, "content": f"body {label}"},
            )
            self.assertEqual(res.status_code, 201, res.text)
            ids.append(res.json()["id"])

        # Pin A and C
        for kid in (ids[0], ids[2]):
            r = self.client.patch(f"/api/v1/knowledge/{kid}", headers=self.headers, json={"pinned": True})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIsNotNone(r.json()["pinned_at"])

        # List puts pinned [A, C] before unpinned [B]
        listed = self.client.get("/api/v1/knowledge?type=note", headers=self.headers).json()["items"]
        self.assertEqual([it["id"] for it in listed], [ids[0], ids[2], ids[1]])

        # Reorder pinned to [C, A]
        reordered = self.client.put(
            "/api/v1/knowledge/pin-order",
            headers=self.headers,
            json={"type": "note", "ids": [ids[2], ids[0]]},
        )
        self.assertEqual(reordered.status_code, 200, reordered.text)
        self.assertEqual([it["id"] for it in reordered.json()["items"]], [ids[2], ids[0]])

        listed2 = self.client.get("/api/v1/knowledge?type=note", headers=self.headers).json()["items"]
        self.assertEqual([it["id"] for it in listed2], [ids[2], ids[0], ids[1]])

        # Unpin C -> A stays pinned at top, B and C follow by recency
        unpin = self.client.patch(f"/api/v1/knowledge/{ids[2]}", headers=self.headers, json={"pinned": False})
        self.assertEqual(unpin.status_code, 200, unpin.text)
        self.assertIsNone(unpin.json()["pinned_at"])
        self.assertIsNone(unpin.json()["pin_order"])
        listed3 = self.client.get("/api/v1/knowledge?type=note", headers=self.headers).json()["items"]
        self.assertEqual(listed3[0]["id"], ids[0])


if __name__ == "__main__":
    unittest.main()
