"""The rules every input follows (docs/design/validation.md and docs/design/web-api.md).

One response lists every problem of the input, each with the name of its field; the status follows the kind of
problem. In a PATCH body a field may be left out (nothing changes) or sent, and ``null`` is accepted only where it
means "clear" or "follow the default". The rules are checked on the resources that have them rather than once per
route, because a client relies on them being the same everywhere.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_agent
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_platform

WORKSPACE_DEFAULTS_NULLABLE = (
    "chat_preset",
    "job_preset",
    "workflow",
)

WORKSPACE_INSTRUCTIONS_NULLABLE = (
    "chat_instructions",
    "job_instructions",
    "task_generation_instructions",
    "process_generation_instructions",
    "review_instructions",
)


class FieldErrorTests(BackendCase):
    def fields(self, reply) -> list[str]:
        return [f["name"] for f in reply.data["error"]["fields"]]

    def test_an_error_about_a_request_field_names_the_field(self):
        bad_name = self.app.call("POST", "/workspaces", {"name": "Bad Name", "display_name": "Bad"})
        self.assertReply(bad_name, 400, "invalid_request")
        self.assertEqual(self.fields(bad_name), ["name"])
        self.assertIn("lowercase", bad_name.data["error"]["fields"][0]["message"])
        self.assertEqual(bad_name.data["error"]["message"], bad_name.data["error"]["fields"][0]["message"])

        self.assertEqual(
            self.fields(self.app.call("POST", "/workspaces", {"name": self.unique(), "display_name": "  "})),
            ["display_name"],
        )
        folder = {"name": self.unique(), "display_name": "A", "work_directory": "/no/such/dir"}
        self.assertEqual(self.fields(self.app.call("POST", "/workspaces", folder)), ["work_directory"])

    def test_a_taken_name_is_a_conflict_that_names_the_field(self):
        name = self.make_workspace()

        duplicate = self.app.call("POST", "/workspaces", {"name": name, "display_name": "Two"})

        self.assertReply(duplicate, 409, "conflict")
        self.assertEqual(self.fields(duplicate), ["name"])

    def test_one_response_lists_every_problem_and_the_status_follows_their_kind(self):
        name = self.make_workspace()
        mixed = {
            "name": name,
            "display_name": " ",
            "work_directory": "/no/such/dir",
        }

        reply = self.app.call("POST", "/workspaces", mixed)

        self.assertReply(reply, 400, "invalid_request")  # a duplicate together with invalid values is not a conflict
        self.assertEqual(sorted(self.fields(reply)), ["display_name", "name", "work_directory"])
        self.assertEqual(reply.data["error"]["message"], reply.data["error"]["fields"][0]["message"])

    def test_an_update_lists_every_problem_and_changes_nothing(self):
        name = self.make_workspace(display_name="One")

        reply = self.app.call("PATCH", f"/workspaces/{name}", {"display_name": " ", "work_directory": "/no/such/dir"})

        self.assertReply(reply, 400, "invalid_request")
        self.assertEqual(self.fields(reply), ["display_name", "work_directory"])
        self.assertEqual(self.app.get(f"/workspaces/{name}")["display_name"], "One")

    def test_every_problem_of_a_malformed_body_is_listed(self):
        reply = self.app.call("POST", "/workspaces", {"unknown": 1})

        self.assertReply(reply, 400, "invalid_request")
        self.assertEqual(set(self.fields(reply)), {"name", "display_name", "unknown"})

    def test_an_error_that_is_not_about_a_field_has_no_fields(self):
        missing = self.app.call("GET", "/workspaces/missing")

        self.assertReply(missing, 404, "not_found")
        self.assertNotIn("fields", missing.data["error"])

    def test_a_workspace_name_that_is_not_valid_in_a_path_is_a_bad_request(self):
        self.assertReply(self.app.call("GET", "/workspaces/Bad_Name"), 400, "invalid_request")
        self.assertReply(self.app.call("GET", "/workspaces/Bad_Name/tasks"), 400, "invalid_request")

    def test_the_api_description_names_workspaces_by_name_with_the_identifier_pattern(self):
        paths = self.app.get("/openapi.json")["paths"]

        self.assertIn("/api/v1/workspaces/{workspace_name}", paths)
        self.assertNotIn("/api/v1/workspaces/{workspace_id}", paths)
        parameter = paths["/api/v1/workspaces/{workspace_name}"]["get"]["parameters"][0]
        self.assertEqual(parameter["schema"]["pattern"], r"^(?:[a-z0-9]|[a-z0-9][a-z0-9-]{0,62}[a-z0-9])$")

    def test_two_creations_of_one_name_at_once_make_one_workspace(self):
        import threading

        name = self.unique("race")
        results: list[int] = []

        def create() -> None:
            results.append(self.app.call("POST", "/workspaces", {"name": name, "display_name": "T"}).status)

        threads = [threading.Thread(target=create) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(sorted(results), [201, 409, 409, 409])


class PatchNullTests(BackendCase):
    """For each resource: fields where ``null`` is refused, and fields where it clears or follows the default."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "agent", "ok")
        cls.workspace = cls.make_workspace_for_class()
        cls.task = cls.app.post(f"/workspaces/{cls.workspace}/tasks", {"title": "t", "content": "c"})["number"]
        cls.chat = cls.app.post(f"/workspaces/{cls.workspace}/chats", {})["number"]
        cls.preset = cls.app.post("/agent-presets", {"name": "patch-preset", "agent_tool_name": "agent"})["id"]
        cls.job = cls.app.post(
            f"/workspaces/{cls.workspace}/jobs",
            {"task_number": cls.task, "queue_number": 1, "preset_id": cls.preset},
        )["number"]
        cls.knowledge = cls.app.post("/knowledge", {"type": "task", "title": "k", "content": "c"})["id"]

    @classmethod
    def make_workspace_for_class(cls) -> str:
        name = cls.unique("patch")
        cls.app.post("/workspaces", {"name": name, "display_name": "P", "work_directory": str(cls.app.work_directory)})
        return name

    def rules(self) -> dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]:
        p = self.workspace
        return {
            "task": (
                f"/workspaces/{p}/tasks/{self.task}",
                ("title", "content", "status", "archived", "pinned"),
                (),
            ),
            "chat": (f"/workspaces/{p}/chats/{self.chat}", ("title", "archived", "pinned"), ("agent_tool_name",)),
            "knowledge": (f"/knowledge/{self.knowledge}", ("type", "title", "content", "archived"), ()),
            "queue": (f"/workspaces/{p}/queues/1", ("name",), ("work_directory", "preset_id", "workflow_name")),
            "job": (
                f"/workspaces/{p}/jobs/{self.job}",
                ("state", "queue_number", "queue_position"),  # a Job leaves its Queue only by being deleted
                ("preset_id", "workflow_name"),
            ),
            "workspace": (f"/workspaces/{p}", ("display_name", "archived"), ("work_directory",)),
        }

    def test_null_in_a_field_that_cannot_be_empty_is_refused_naming_the_field(self):
        for name, (path, refused, _nullable) in self.rules().items():
            for field in refused:
                with self.subTest(resource=name, field=field):
                    reply = self.app.call("PATCH", path, {field: None})
                    self.assertReply(reply, 400, "invalid_request")
                    self.assertEqual([f["name"] for f in reply.data["error"]["fields"]], [field])
                    self.assertIn("null", reply.data["error"]["message"])

    def test_null_where_it_means_clear_or_follow_the_default_is_accepted(self):
        for name, (path, _refused, nullable) in self.rules().items():
            for field in nullable:
                with self.subTest(resource=name, field=field):
                    self.assertReply(self.app.call("PATCH", path, {field: None}), 200)

    def test_a_field_left_out_changes_nothing(self):
        pinned = self.app.patch(f"/workspaces/{self.workspace}/tasks/{self.task}", {"pinned": True})

        edited = self.app.patch(f"/workspaces/{self.workspace}/tasks/{self.task}", {"title": "new"})

        self.assertEqual(edited["title"], "new")
        self.assertEqual((edited["pinned_at"], edited["content"]), (pinned["pinned_at"], pinned["content"]))

    def test_an_empty_body_is_refused(self):
        rules = self.rules()
        for name in ("task", "chat", "queue"):
            with self.subTest(resource=name):
                self.assertReply(self.app.call("PATCH", rules[name][0], {}), 400, "invalid_request")
