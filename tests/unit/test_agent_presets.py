"""Tests for PR 6: Agent Presets CRUD, ordering, ON DELETE SET NULL, and access policy."""

from __future__ import annotations

import sys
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


class Pr6PresetsTests(unittest.TestCase):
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
        admin_tok = TokenService(self.app.state.database).create(
            name="admin",
            role="admin",
            workspaces=["*"],
        )
        self.headers = {"Authorization": f"Bearer {admin_tok.secret}"}
        reader_tok = TokenService(self.app.state.database).create(
            name="reader",
            role="viewer",
            workspaces=["demo"],
        )
        self.reader_headers = {"Authorization": f"Bearer {reader_tok.secret}"}

    def tearDown(self) -> None:
        self.app.state.chat_agent.request_shutdown()
        self.app.state.chat_agent.wait_idle(timeout=5)
        self.app.state.acp_pool.request_shutdown()
        self.app.state.acp_pool.wait_for_shutdown(time.monotonic() + 5)
        self._tmp.cleanup()

    def test_preset_crud_order_fk_cleanup_and_policy(self) -> None:
        # Create an Agent and an instruction Knowledge item
        ag = self.client.post(
            "/api/v1/agent-tools",
            headers=self.headers,
            json={
                "name": "coder",
                "display_name": "Coder",
                "type": "acp",
                "config": {
                    "command": sys.executable,
                    "configs": [
                        {"name": "Default", "session_settings": {}},
                        {"name": "Architect", "session_settings": {"mode": "architect"}},
                    ],
                },
            },
        )
        self.assertEqual(ag.status_code, 201, ag.text)

        k = self.client.post(
            "/api/v1/knowledge",
            headers=self.headers,
            json={"type": "instruction", "title": "Strict Review", "content": "Review thoroughly."},
        )
        self.assertEqual(k.status_code, 201, k.text)
        kid = k.json()["id"]

        note = self.client.post(
            "/api/v1/knowledge",
            headers=self.headers,
            json={"type": "note", "title": "Just a Note", "content": "not an instruction"},
        )
        self.assertEqual(note.status_code, 201, note.text)

        preset_k = self.client.post(
            "/api/v1/knowledge",
            headers=self.headers,
            json={"type": "preset", "title": "Base Preset Rule", "content": "Follow base preset."},
        )
        self.assertEqual(preset_k.status_code, 201, preset_k.text)
        pkid = preset_k.json()["id"]

        # Any Knowledge type can be attached to a Preset (open backend); duplicates and >3 items are rejected
        note_preset = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={"name": "Note Preset", "prompt_knowledge_ids": [note.json()["id"]]},
        )
        self.assertEqual(note_preset.status_code, 201, note_preset.text)
        self.assertEqual(
            [item["id"] for item in note_preset.json()["prompt_knowledges"]],
            [note.json()["id"]],
        )
        self.assertEqual(
            self.client.delete(f"/api/v1/agent-presets/{note_preset.json()['id']}", headers=self.headers).status_code,
            204,
        )

        bad_dup = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={"name": "Dup", "prompt_knowledge_ids": [kid, kid]},
        )
        self.assertEqual(bad_dup.status_code, 400, bad_dup.text)

        bad_too_many = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={"name": "TooMany", "prompt_knowledge_ids": [kid, pkid, kid, pkid]},
        )
        self.assertEqual(bad_too_many.status_code, 400, bad_too_many.text)

        # Reject unknown agent_config_name
        bad_cfg = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={"name": "Bad Config", "agent_tool_name": "coder", "agent_config_name": "NonExistent"},
        )
        self.assertEqual(bad_cfg.status_code, 400, bad_cfg.text)

        # Create two presets (p1 with both preset + instruction knowledge items)
        p1 = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={
                "name": "Review (Coder)",
                "agent_tool_name": "coder",
                "agent_config_name": "Architect",
                "prompt_knowledge_ids": [pkid, kid],
            },
        )
        self.assertEqual(p1.status_code, 201, p1.text)
        p1_data = p1.json()
        self.assertEqual(p1_data["agent_tool"]["name"], "coder")
        self.assertEqual(p1_data["agent_config_name"], "Architect")
        self.assertEqual([item["id"] for item in p1_data["prompt_knowledges"]], [pkid, kid])

        p2 = self.client.post(
            "/api/v1/agent-presets",
            headers=self.headers,
            json={"name": "Quick Chat", "agent_tool_name": "coder"},
        )
        self.assertEqual(p2.status_code, 201, p2.text)
        self.assertIsNone(p2.json()["agent_config_name"])
        self.assertEqual(p2.json()["prompt_knowledges"], [])
        p1_id, p2_id = p1_data["id"], p2.json()["id"]

        # Reader can list presets (including seeded Chat and Task presets), but cannot create/reorder/delete
        r_list = self.client.get("/api/v1/agent-presets", headers=self.reader_headers)
        self.assertEqual(r_list.status_code, 200, r_list.text)
        items = r_list.json()["items"]
        self.assertEqual(
            [
                (
                    it["name"],
                    it["agent_tool"]["name"] if it["agent_tool"] else None,
                    it["agent_config_name"],
                    [k["title"] for k in it["prompt_knowledges"]],
                )
                for it in items[:4]
            ],
            [
                ("Chat", "antigravity-cli", "Gemini Helium Medium", ["Chat Instructions"]),
                ("Task", "antigravity-cli", "Gemini Helium Medium", ["Task Instructions"]),
                ("Task Review", "antigravity-cli", "Gemini Helium Medium", ["Task Review Instructions"]),
                ("Artifact Review", "antigravity-cli", "Gemini Helium Medium", ["Artifact Review Instructions"]),
            ],
        )
        seed_ids = [it["id"] for it in items[:4]]
        self.assertEqual([it["id"] for it in items], [*seed_ids, p1_id, p2_id])

        r_post = self.client.post("/api/v1/agent-presets", headers=self.reader_headers, json={"name": "No"})
        self.assertEqual(r_post.status_code, 403)

        # Reorder presets to [seed_ids..., p2, p1]
        reordered = self.client.put(
            "/api/v1/agent-presets/order",
            headers=self.headers,
            json={"ids": [*seed_ids, p2_id, p1_id]},
        )
        self.assertEqual(reordered.status_code, 200, reordered.text)
        self.assertEqual([it["id"] for it in reordered.json()["items"]], [*seed_ids, p2_id, p1_id])

        # Patch preset name & agent_config_name
        patched = self.client.patch(
            f"/api/v1/agent-presets/{p1_id}",
            headers=self.headers,
            json={"name": "Deep Review", "agent_config_name": "Default"},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["name"], "Deep Review")
        self.assertEqual(patched.json()["agent_config_name"], "Default")

        # Deleting linked Knowledge removes it from prompt_knowledges (ON DELETE CASCADE)
        self.assertEqual(self.client.delete(f"/api/v1/knowledge/{kid}", headers=self.headers).status_code, 204)
        after_k_del = self.client.get(f"/api/v1/agent-presets/{p1_id}", headers=self.headers).json()
        self.assertEqual([item["id"] for item in after_k_del["prompt_knowledges"]], [pkid])

        # Delete preset
        self.assertEqual(self.client.delete(f"/api/v1/agent-presets/{p2_id}", headers=self.headers).status_code, 204)
        remaining = self.client.get("/api/v1/agent-presets", headers=self.headers).json()["items"]
        self.assertEqual([it["id"] for it in remaining], [*seed_ids, p1_id])


if __name__ == "__main__":
    unittest.main()
