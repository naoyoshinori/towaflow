"""Workspaces and Workspace settings, through the Web API.

Specification: docs/workspace-settings.md, docs/design/web-api.md.
"""

from __future__ import annotations

import pytest

from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_workspace


def configuration_issues(app, workspace: str) -> list[str]:
    """The kinds of configuration warning the notification list holds for one Workspace."""
    listed = app.get("/notifications")["items"]
    return [
        n["source"]["issue"]
        for n in listed
        if n["kind"] == "configuration_issue" and n["source"].get("workspace_name") == workspace
    ]


class CreatingAWorkspaceTests(BackendCase):
    def test_a_new_workspace_has_one_idle_queue_and_follows_the_system_messages(self):
        name = self.unique()
        created = self.assertReply(
            self.app.call(
                "POST",
                "/workspaces",
                {"name": name, "display_name": "Demo", "work_directory": str(self.app.work_directory)},
            ),
            201,
        ).data

        self.assertEqual((created["name"], created["display_name"]), (name, "Demo"))
        self.assertEqual(created["work_directory"], str(self.app.work_directory))
        self.assertFalse(created["archived"])
        self.assertNotIn("id", created)
        self.assertNotIn("chat_instructions", created)

        queues = self.app.get(f"/workspaces/{name}/queues")["items"]
        self.assertEqual([(q["name"], q["state"]) for q in queues], [("Queue", "stopped")])
        self.assertEqual(self.app.get(f"/workspaces/{name}")["display_name"], "Demo")  # persisted

    def test_a_workspace_without_a_work_directory_is_saved_and_a_warning_is_raised(self):
        name = self.unique()
        created = self.assertReply(
            self.app.call("POST", "/workspaces", {"name": name, "display_name": "No folder"}), 201
        )

        self.assertIsNone(created.data["work_directory"])
        self.assertIn("no_work_directory", configuration_issues(self.app, name))

    def test_the_warning_goes_when_a_work_directory_is_set(self):
        name = self.unique()
        self.app.post("/workspaces", {"name": name, "display_name": "Later"})

        self.app.patch(f"/workspaces/{name}", {"work_directory": str(self.app.work_directory)})

        self.assertNotIn("no_work_directory", configuration_issues(self.app, name))

    def test_a_work_directory_that_is_missing_or_not_a_directory_is_refused(self):
        missing = self.app.work_directory / "missing"
        a_file = self.app.work_directory / "a-file.txt"
        a_file.write_text("not a folder")
        for path in (missing, a_file):
            name = self.unique()
            reply = self.assertReply(
                self.app.call(
                    "POST", "/workspaces", {"name": name, "display_name": "Bad", "work_directory": str(path)}
                ),
                400,
                "invalid_request",
            )
            self.assertEqual([f["name"] for f in reply.data["error"]["fields"]], ["work_directory"])
            self.assertReply(self.app.call("GET", f"/workspaces/{name}"), 404, "not_found")  # nothing was created

    def test_an_existing_workspace_cannot_be_moved_to_an_unusable_folder(self):
        name = self.make_workspace()

        self.assertReply(
            self.app.call("PATCH", f"/workspaces/{name}", {"work_directory": str(self.app.work_directory / "gone")}),
            400,
            "invalid_request",
        )

        self.assertEqual(self.app.get(f"/workspaces/{name}")["work_directory"], str(self.app.work_directory))

    def test_a_refused_creation_leaves_no_workspace_no_queue_and_no_audit_entry(self):
        name = self.unique()
        before = self.app.get("/audit?page_size=1")["items"][0]["id"]

        self.assertReply(
            self.app.call(
                "POST", "/workspaces", {"name": name, "display_name": "T", "defaults": {"chat_preset": 999999}}
            ),
            400,
            "invalid_request",
        )

        self.assertReply(self.app.call("GET", f"/workspaces/{name}"), 404, "not_found")
        self.assertNotIn(name, [p["name"] for p in self.app.get("/workspaces?archive=all")["items"]])
        newer = [e for e in self.app.get("/audit?page_size=500")["items"] if e["id"] > before]
        self.assertEqual(newer, [])

    def test_a_blank_work_directory_means_none_and_the_list_is_in_name_order(self):
        later, earlier = self.unique("zz"), self.unique("aa")
        self.app.post("/workspaces", {"name": later, "display_name": "Z", "work_directory": " "})
        self.app.post("/workspaces", {"name": earlier, "display_name": "A"})

        self.assertIsNone(self.app.get(f"/workspaces/{later}")["work_directory"])
        names = [p["name"] for p in self.app.get("/workspaces?archive=all")["items"]]
        self.assertEqual(names, sorted(names))
        self.assertReply(self.app.call("GET", "/workspaces?archive=deleted"), 400, "invalid_request")

    def test_the_name_must_be_valid_and_unused_and_the_title_present(self):
        taken = self.make_workspace()
        for body, status, code in (
            ({"name": "Upper Case", "display_name": "x"}, 400, "invalid_request"),
            ({"name": "-leading", "display_name": "x"}, 400, "invalid_request"),
            ({"name": "a" * 65, "display_name": "x"}, 400, "invalid_request"),
            ({"name": self.unique(), "display_name": ""}, 400, "invalid_request"),
            ({"name": self.unique()}, 400, "invalid_request"),
            ({"name": self.unique(), "display_name": "x", "unknown_field": 1}, 400, "invalid_request"),
            ({"name": taken, "display_name": "again"}, 409, "conflict"),
        ):
            with self.subTest(body=body):
                self.assertReply(self.app.call("POST", "/workspaces", body), status, code)


class ChangingAWorkspaceTests(BackendCase):
    def test_the_title_can_change_but_the_name_cannot(self):
        name = self.make_workspace()

        changed = self.assertReply(self.app.call("PATCH", f"/workspaces/{name}", {"display_name": "Renamed"}), 200).data
        refused = self.assertReply(
            self.app.call("PATCH", f"/workspaces/{name}", {"name": "other-name"}), 400, "invalid_request"
        )

        self.assertEqual(changed["display_name"], "Renamed")
        self.assertEqual(refused.data["error"]["fields"][0]["name"], "name")
        self.assertEqual(self.app.get(f"/workspaces/{name}")["name"], name)
        self.assertReply(self.app.call("GET", "/workspaces/other-name"), 404)

    def test_a_title_cannot_be_emptied_or_cleared(self):
        name = self.make_workspace()
        for value in ("", None):
            with self.subTest(value=value):
                self.assertReply(self.app.call("PATCH", f"/workspaces/{name}", {"display_name": value}), 400)

    def test_archive_hides_a_workspace_from_the_active_list_and_restore_brings_it_back(self):
        name = self.make_workspace()

        def listed(filter_: str) -> list[str]:
            return [p["name"] for p in self.app.get(f"/workspaces?archive={filter_}")["items"]]

        archived = self.app.patch(f"/workspaces/{name}", {"archived": True})
        self.assertTrue(archived["archived"])
        self.assertNotIn(name, listed("active"))
        self.assertIn(name, listed("archived"))
        self.assertIn(name, listed("all"))
        self.assertTrue(self.app.get(f"/workspaces/{name}")["archived"])  # still readable

        restored = self.app.patch(f"/workspaces/{name}", {"archived": False})
        self.assertFalse(restored["archived"])
        self.assertIn(name, listed("active"))
        self.assertNotIn(name, listed("archived"))

    def test_archived_can_be_sent_with_other_changes_and_must_be_a_json_boolean(self):
        name = self.make_workspace()

        both = self.app.patch(f"/workspaces/{name}", {"display_name": "Both", "archived": True})
        self.assertEqual((both["display_name"], both["archived"]), ("Both", True))

        for value in ("true", 1, 0, "", None):
            with self.subTest(value=value):
                self.assertReply(
                    self.app.call("PATCH", f"/workspaces/{name}", {"archived": value}), 400, "invalid_request"
                )
        self.assertTrue(self.app.get(f"/workspaces/{name}")["archived"])
        gone = self.app.call("PATCH", f"/workspaces/{name}/archive", {"archived": False})
        self.assertIn(gone.status, (404, 405))  # the separate archive route no longer exists

    def test_a_clearing_value_removes_the_work_directory(self):  # API contract: explicit null clears
        name = self.make_workspace()

        cleared = self.app.patch(f"/workspaces/{name}", {"work_directory": None})

        self.assertIsNone(cleared["work_directory"])
        self.assertIn("no_work_directory", configuration_issues(self.app, name))

    def test_an_unknown_workspace_is_404(self):
        for method, path, body in (
            ("GET", "/workspaces/ghost", None),
            ("PATCH", "/workspaces/ghost", {"display_name": "x"}),
            ("PATCH", "/workspaces/ghost", {"archived": True}),
            ("GET", "/workspaces/ghost/queues", None),
        ):
            with self.subTest(path=path):
                self.assertReply(self.app.call(method, path, body), 404, "not_found")


class WorkspaceLastChatExecutionTests(BackendCase):
    def test_new_workspace_has_empty_last_chat_execution_fields(self):
        name = self.make_workspace()
        ws = self.app.get(f"/workspaces/{name}")
        self.assertIsNone(ws["last_agent_tool"])
        self.assertIsNone(ws["last_agent_config_name"])
        self.assertNotIn("last_instruction_knowledge_id", ws)


class WorkspaceQueuesTests(BackendCase):
    def test_queues_are_added_renamed_and_deleted(self):
        name = self.make_workspace()

        added = self.assertReply(self.app.call("POST", f"/workspaces/{name}/queues", {"name": "Review"}), 201).data
        self.assertEqual((added["name"], added["state"], added["number"]), ("Review", "stopped", 2))

        renamed = self.app.patch(f"/workspaces/{name}/queues/{added['number']}", {"name": "Reviews"})
        self.assertEqual(renamed["name"], "Reviews")

        self.assertReply(self.app.call("DELETE", f"/workspaces/{name}/queues/{added['number']}"), 204)
        self.assertReply(self.app.call("GET", f"/workspaces/{name}/queues/{added['number']}"), 404, "not_found")
        self.assertEqual([q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]], ["Queue"])

    def test_queues_can_be_reordered_and_order_is_preserved(self):
        name = self.make_workspace()
        second = self.app.post(f"/workspaces/{name}/queues", {"name": "Second"})
        third = self.app.post(f"/workspaces/{name}/queues", {"name": "Third"})

        self.assertEqual(
            [q["number"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]],
            [1, second["number"], third["number"]],
        )

        reordered = self.app.put(f"/workspaces/{name}/queues/order", {"numbers": [third["number"], 1]})["items"]
        self.assertEqual([q["number"] for q in reordered], [third["number"], 1, second["number"]])
        self.assertEqual([q["sort_order"] for q in reordered], [0, 1, 2])
        self.assertEqual(
            [q["number"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]],
            [third["number"], 1, second["number"]],
        )

    def test_queues_may_share_a_name(self):
        name = self.make_workspace()

        first = self.assertReply(self.app.call("POST", f"/workspaces/{name}/queues", {"name": "Review"}), 201).data
        second = self.assertReply(self.app.call("POST", f"/workspaces/{name}/queues", {"name": "Review"}), 201).data
        same_as_first = self.app.patch(f"/workspaces/{name}/queues/{second['number']}", {"name": "Queue"})

        self.assertNotEqual(first["number"], second["number"])
        self.assertEqual(same_as_first["name"], "Queue")  # also the name a new Workspace's first Queue has
        self.assertEqual(
            sorted(q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]),
            ["Queue", "Queue", "Review"],
        )

    def test_queue_numbers_are_local_to_their_workspace(self):
        one, two = self.make_workspace(), self.make_workspace()

        self.app.post(f"/workspaces/{one}/queues", {"name": "Extra"})

        self.assertEqual([q["number"] for q in self.app.get(f"/workspaces/{one}/queues")["items"]], [1, 2])
        self.assertEqual([q["number"] for q in self.app.get(f"/workspaces/{two}/queues")["items"]], [1])

    def test_a_queue_work_directory_is_stored_as_given_and_can_be_cleared(self):
        name = self.make_workspace()
        absolute = str(self.app.work_directory)

        relative = self.app.post(f"/workspaces/{name}/queues", {"name": "Rel", "work_directory": "sub/dir"})
        as_given = self.app.patch(f"/workspaces/{name}/queues/{relative['number']}", {"work_directory": absolute})
        cleared = self.app.patch(f"/workspaces/{name}/queues/{relative['number']}", {"work_directory": None})

        self.assertEqual(relative["work_directory"], "sub/dir")
        self.assertEqual(as_given["work_directory"], absolute)
        self.assertIsNone(cleared["work_directory"])

    def test_queue_input_is_validated(self):
        name = self.make_workspace()
        number = self.app.get(f"/workspaces/{name}/queues")["items"][0]["number"]
        for method, path, body in (
            ("POST", f"/workspaces/{name}/queues", {"name": ""}),
            ("POST", f"/workspaces/{name}/queues", {}),
            ("PATCH", f"/workspaces/{name}/queues/{number}", {"name": ""}),
            ("PATCH", f"/workspaces/{name}/queues/{number}", {"name": None}),
        ):
            with self.subTest(method=method, body=body):
                self.assertReply(self.app.call(method, path, body), 400, "invalid_request")
        self.assertEqual(self.app.get(f"/workspaces/{name}/queues/{number}")["name"], "Queue")

    def test_an_unknown_queue_is_404(self):
        name = self.make_workspace()
        for method, body in (("GET", None), ("PATCH", {"name": "x"}), ("DELETE", None)):
            with self.subTest(method=method):
                self.assertReply(self.app.call(method, f"/workspaces/{name}/queues/99", body), 404, "not_found")


class WorkspaceAccessTests(BackendCase):
    def test_a_token_with_a_role_in_one_workspace_cannot_reach_another_one(self):
        inside, outside = self.make_workspace(), self.make_workspace()
        secret = self.app.make_token(self.unique("limited"), "user", [inside])

        self.assertReply(self.app.call("GET", f"/workspaces/{inside}", token=secret), 200)
        self.assertReply(self.app.call("GET", f"/workspaces/{inside}/queues", token=secret), 200)
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}", token=secret), 404, "not_found")
        self.assertReply(self.app.call("PATCH", f"/workspaces/{outside}", {"display_name": "x"}, token=secret), 404)
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}/queues", token=secret), 404)
        self.assertEqual(self.app.get(f"/workspaces/{outside}")["display_name"], outside.upper())  # nothing changed


class WorkspacePermissionRuleTests(BackendCase):
    """The saved permission rules of a Workspace."""

    TOOLS = [
        "towaflow:task_list",
        "towaflow:task_get",
        "towaflow:task_create",
        "towaflow:task_update",
        "towaflow:knowledge_list",
        "towaflow:knowledge_get",
        "towaflow:knowledge_create",
        "towaflow:knowledge_update",
    ]

    def rules(self, name: str, token: str | None = None) -> list[dict]:
        if token is None:
            return self.app.get(f"/workspaces/{name}/permissions")["items"]
        return self.app.call("GET", f"/workspaces/{name}/permissions", token=token).data["items"]

    def test_a_new_workspace_starts_with_the_eight_tools_of_towaflow(self):
        name = self.make_workspace()

        rules = self.rules(name)

        self.assertEqual([r["tool_name"] for r in rules], self.TOOLS)
        self.assertTrue(all(r["kind"] == "mcp" and r["match_target"] == "" and r["label"] for r in rules))
        self.assertEqual({r["created_by"] for r in rules}, {"system"})
        self.assertNotIn("permission_policy", self.app.get(f"/workspaces/{name}"))

    def test_a_rule_is_deleted_and_the_deletion_is_audited(self):
        name = self.make_workspace()
        gone = self.rules(name)[2]

        self.assertReply(self.app.call("DELETE", f"/workspaces/{name}/permissions/{gone['id']}"), 204)

        self.assertNotIn(gone["id"], [r["id"] for r in self.rules(name)])
        kinds = [
            e["kind"] for e in self.app.get("/audit?page_size=500")["items"] if e["detail"].get("workspace") == name
        ]
        self.assertIn("workspace_permission.deleted", kinds)
        self.assertReply(
            self.app.call("DELETE", f"/workspaces/{name}/permissions/{gone['id']}"), 404, "not_found"
        )  # it is gone

    def test_a_rule_of_another_workspace_is_not_found(self):
        mine, other = self.make_workspace(), self.make_workspace()
        theirs = self.rules(other)[0]["id"]

        self.assertReply(self.app.call("DELETE", f"/workspaces/{mine}/permissions/{theirs}"), 404, "not_found")
        self.assertEqual(len(self.rules(other)), 8)

    def test_user_can_delete_and_viewer_can_only_list(self):
        name = self.make_workspace()
        viewer = self.app.make_token(self.unique("viewer"), "viewer", [name])
        user = self.app.make_token(self.unique("user"), "user", [name])
        target = self.rules(name)[0]["id"]

        self.assertEqual(len(self.rules(name, token=viewer)), 8)
        self.assertReply(
            self.app.call("DELETE", f"/workspaces/{name}/permissions/{target}", token=viewer), 403, "forbidden"
        )
        self.assertReply(self.app.call("DELETE", f"/workspaces/{name}/permissions/{target}", token=user), 204)
        self.assertEqual(len(self.rules(name)), 7)

    def test_permissions_list_supports_search_sort_and_pagination(self):
        name = self.make_workspace()
        first_page = self.app.get(f"/workspaces/{name}/permissions?sort=label&order=asc&page=1&page_size=2")
        self.assertEqual(first_page["total"], 8)
        self.assertEqual(first_page["page"], 1)
        self.assertEqual(first_page["page_size"], 2)
        self.assertEqual(first_page["total_pages"], 4)
        self.assertEqual(len(first_page["items"]), 2)
        labels = [r["label"] for r in self.app.get(f"/workspaces/{name}/permissions?sort=label&order=asc")["items"]]
        self.assertEqual(labels, sorted(labels, key=str.lower))

        filtered = self.app.get(f"/workspaces/{name}/permissions?q=task")
        self.assertEqual(filtered["total"], 4)
        self.assertEqual(len(filtered["items"]), 4)

    def test_the_old_policy_switches_are_gone(self):
        name = self.make_workspace()

        reply = self.app.call("PATCH", f"/workspaces/{name}/permissions", {"task_create": True})

        self.assertEqual(reply.status, 405)
