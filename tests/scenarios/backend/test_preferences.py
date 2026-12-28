"""Generic namespaced client preferences.

Specification: docs/design/web-api.md.
Every authenticated caller may read a namespace; changing or deleting preferences needs the ``definitions`` grant.
Backend domain logic (such as configuration warnings) never depends on client preferences.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_agent
from tests.support.app import BackendCase
from tests.support.events import EventStream

pytestmark = pytest.mark.domain_platform

NAMESPACE = "towaflow.web"


class PreferencesTests(BackendCase):
    def setUp(self) -> None:
        self.addCleanup(self.app.put, f"/client-preferences/{NAMESPACE}", {"values": {}})

    def issues(self, workspace: str) -> set[str]:
        listed = self.app.get("/notifications")["items"]
        return {
            n["source"]["issue"]
            for n in listed
            if n["kind"] == "configuration_issue" and n["source"].get("workspace_name") == workspace
        }

    def test_a_new_namespace_is_empty(self):
        fresh = self.app.get(f"/client-preferences/{self.unique('ns')}")
        self.assertEqual(fresh["values"], {})
        self.assertIsNone(fresh["updated_at"])

    def test_patch_merges_deletes_null_keys_put_replaces_and_delete_removes_a_key(self):
        first = self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"background_automation": True}})
        self.assertEqual(first["namespace"], NAMESPACE)
        self.assertEqual(first["values"], {"background_automation": True})
        self.assertIsNotNone(first["updated_at"])

        second = self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"language": "ja"}})
        self.assertEqual(second["values"], {"background_automation": True, "language": "ja"})

        # Explicit null in PATCH removes that key while keeping others
        removed = self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"background_automation": None}})
        self.assertEqual(removed["values"], {"language": "ja"})

        # PUT replaces the whole namespace
        replaced = self.app.put(f"/client-preferences/{NAMESPACE}", {"values": {"theme": "dark", "density": 2}})
        self.assertEqual(replaced["values"], {"theme": "dark", "density": 2})
        self.assertEqual(self.app.get(f"/client-preferences/{NAMESPACE}")["values"], {"theme": "dark", "density": 2})

        # DELETE removes a single key and is idempotent when already absent
        self.assertReply(self.app.call("DELETE", f"/client-preferences/{NAMESPACE}/theme"), 204)
        self.assertReply(self.app.call("DELETE", f"/client-preferences/{NAMESPACE}/theme"), 204)
        self.assertEqual(self.app.get(f"/client-preferences/{NAMESPACE}")["values"], {"density": 2})

        kinds = [e["kind"] for e in self.app.get("/audit?page_size=500")["items"]]
        self.assertIn("client_preferences.updated", kinds)
        self.assertIn("client_preferences.deleted", kinds)

    def test_invalid_namespaces_keys_values_or_bodies_are_refused_and_change_nothing(self):
        self.app.put(f"/client-preferences/{NAMESPACE}", {"values": {"language": "en"}})

        self.assertReply(self.app.call("GET", "/client-preferences/Bad_Namespace"), 400, "invalid_request")
        self.assertReply(
            self.app.call("PATCH", "/client-preferences/-leading", {"values": {"a": 1}}), 400, "invalid_request"
        )
        for body in (
            {"values": {"": "empty-key"}},
            {"values": {" padded ": 1}},
            {"values": {"huge": "x" * 9000}},
            {"values": "not-an-object"},
            {"values": {"language": "ja"}, "extra": 1},
            {},
        ):
            with self.subTest(body=body):
                self.assertReply(
                    self.app.call("PATCH", f"/client-preferences/{NAMESPACE}", body), 400, "invalid_request"
                )
        self.assertEqual(self.app.get(f"/client-preferences/{NAMESPACE}")["values"], {"language": "en"})

    def test_viewer_reads_and_user_or_admin_changes(self):
        viewer = self.app.make_token(self.unique("viewer"), "viewer", ["*"])
        user = self.app.make_token(self.unique("user"), "user", ["*"])
        admin = self.app.make_token(self.unique("admin"), "admin", ["*"])

        self.assertReply(self.app.call("GET", f"/client-preferences/{NAMESPACE}", token=viewer), 200)
        self.assertReply(self.app.call("GET", f"/client-preferences/{NAMESPACE}", token=user), 200)
        self.assertReply(self.app.call("GET", f"/client-preferences/{NAMESPACE}", token=admin), 200)
        self.assertReply(self.app.call("GET", f"/client-preferences/{NAMESPACE}", token=""), 401, "unauthorized")

        self.assertReply(
            self.app.call("PATCH", f"/client-preferences/{NAMESPACE}", {"values": {"a": 1}}, token=viewer), 403
        )
        self.assertReply(
            self.app.call("PUT", f"/client-preferences/{NAMESPACE}", {"values": {"a": 1}}, token=viewer), 403
        )
        self.assertReply(self.app.call("DELETE", f"/client-preferences/{NAMESPACE}/a", token=viewer), 403)

        self.assertReply(
            self.app.call("PATCH", f"/client-preferences/{NAMESPACE}", {"values": {"a": 1}}, token=user), 200
        )
        self.assertReply(self.app.call("DELETE", f"/client-preferences/{NAMESPACE}/a", token=user), 204)

    def test_the_job_preset_warning_is_independent_of_client_preferences(self):
        add_agent(self.app, self.unique("agent"), "ok")
        empty_preset = self.app.post("/agent-presets", {"name": self.unique("empty-preset")})["id"]
        workspace = self.make_workspace()
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"preset_id": empty_preset})
        self.assertEqual(self.issues(workspace), {"queue_preset_no_agent"})

        self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"background_automation": True}})
        self.assertEqual(self.issues(workspace), {"queue_preset_no_agent"})

        self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"background_automation": False}})
        self.assertEqual(self.issues(workspace), {"queue_preset_no_agent"})

    def test_a_change_is_told_to_every_authenticated_token(self):
        reader = self.app.make_token(self.unique("reader"), "viewer", ["*"])
        definitions = self.app.make_token(self.unique("user"), "user", ["*"])
        audit = self.app.make_token(self.unique("admin"), "admin", ["*"])

        with (
            EventStream(self.app, reader) as r,
            EventStream(self.app, definitions) as d,
            EventStream(self.app, audit) as a,
        ):
            for stream in (r, d, a):
                stream.next_event()
            self.app.patch(f"/client-preferences/{NAMESPACE}", {"values": {"language": "ja"}})
            seen = {
                name: {area for c in stream.changes_until_quiet() for area in c["areas"]} - {"notifications"}
                for name, stream in (("reader", r), ("definitions", d), ("audit", a))
            }

        self.assertEqual(seen["reader"], {"client_preferences"})
        self.assertIn("client_preferences", seen["definitions"])
        self.assertIn("client_preferences", seen["audit"])
