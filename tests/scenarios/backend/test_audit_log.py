"""The Audit Log, through the Web API.

Security-relevant and configuration events are appended to the log: token creation and revocation, Job state changes,
and changes to Workspaces, Agents, Workflows and the System defaults. The log is read-only, ordered by its append
sequence, and never holds a secret.
"""

from __future__ import annotations

import json
import sys

import pytest

from tests.scenarios.backend.test_queue_runs import RunCase
from tests.support.agents import wait_for_job

pytestmark = pytest.mark.domain_platform


class AuditCase(RunCase):
    def entries(self, query: str = "") -> list[dict]:
        return self.app.get(f"/audit{query}")["items"]

    def newest_id(self) -> int:
        return self.entries("?page_size=1")[0]["id"]

    def since(self, marker: int, requests_only: bool = False) -> list[dict]:
        """The entries made after ``marker``. With ``requests_only`` the Queue's own records (client ``runtime``) are
        left out: a Job of an earlier test on this shared daemon may still finish and be recorded at any moment."""
        found = [e for e in reversed(self.entries("?page_size=500")) if e["id"] > marker]  # oldest first
        return [e for e in found if not (requests_only and e["client"] == "runtime")]


class RecordingTests(AuditCase):
    def test_token_creation_and_revocation_are_recorded_with_who_and_how(self):
        marker = self.newest_id()

        created = self.app.post("/tokens", {"name": "audited", "role": "admin", "workspaces": ["*"]})
        self.app.post("/tokens/audited/revoke")

        kinds = [(e["kind"], e["who"], e["client"]) for e in self.since(marker, requests_only=True)]
        self.assertEqual(kinds, [("token.created", "daemon", "web-api"), ("token.revoked", "daemon", "web-api")])
        detail = self.since(marker)[0]["detail"]
        self.assertEqual(detail, {"name": "audited", "role": "admin", "workspaces": ["*"]})
        self.assertNotIn(created["secret"], json.dumps(self.since(marker)))

    def test_a_change_made_with_a_token_names_that_token(self):
        secret = self.app.make_token("changer", "admin", ["*"])
        marker = self.newest_id()

        self.app.call(
            "POST",
            "/workspaces",
            {"name": self.unique("t"), "display_name": "T", "work_directory": str(self.app.work_directory)},
            token=secret,
        )

        mine = [e for e in self.since(marker) if e["kind"] == "workspace.created"]
        self.assertEqual([(e["who"], e["client"]) for e in mine], [("token:changer", "web-api")])

    def test_archiving_with_other_changes_records_the_state_the_update_leaves(self):
        name = self.make_workspace()
        marker = self.newest_id()

        self.app.patch(f"/workspaces/{name}", {"display_name": "Renamed and archived", "archived": True})

        mine = [e for e in self.since(marker) if e["kind"].startswith("workspace.")]
        self.assertEqual([e["kind"] for e in mine], ["workspace.updated", "workspace.archived"])
        self.app.patch(f"/workspaces/{name}", {"archived": False})
        unarchived = [
            e for e in self.app.get("/audit?q=workspace.unarchived")["items"] if e["detail"].get("name") == name
        ]
        self.assertEqual([e["kind"] for e in unarchived], ["workspace.unarchived"])
        self.assertTrue(mine[0]["detail"]["archived"])  # not the value from before the change
        self.assertEqual(mine[0]["detail"]["display_name"], "Renamed and archived")

    def test_a_jobs_state_changes_are_recorded_in_order(self):
        workspace = self.workspace_with_queues()
        marker = self.newest_id()
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        kinds = [
            e["kind"]
            for e in self.since(marker)
            if e["kind"].startswith("job.") and e["detail"].get("number") == job["number"]
        ]

        self.assertEqual(kinds, ["job.created", "job.started", "job.completed"])

    def test_agent_and_workflow_and_default_changes_are_recorded(self):
        marker = self.newest_id()
        name = self.unique("audit-agent")
        body = {
            "name": name,
            "display_name": name,
            "type": "command",
            "config": {"command": sys.executable, "options": ""},
        }

        self.app.post("/agent-tools", body)
        self.app.call("PATCH", f"/agent-tools/{name}", {**body, "display_name": "Renamed"})
        self.app.delete(f"/agent-tools/{name}")
        self.app.call("PATCH", "/system/settings/runtime", {"max_concurrent_runs": 4})

        kinds = [e["kind"] for e in self.since(marker, requests_only=True)]
        self.assertEqual(kinds, ["agent.created", "agent.updated", "agent.deleted", "system.runtime.updated"])

    def test_a_refused_change_leaves_no_record(self):
        marker = self.newest_id()

        self.app.call("POST", "/tokens", {"name": "bad"})
        self.app.call("POST", "/tokens/nothing/revoke")

        self.assertEqual(self.since(marker, requests_only=True), [])

    def test_the_log_cannot_be_written_through_the_api(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                self.assertReply(self.app.call(method, "/audit", {}), 405, "method_not_allowed")

    def test_a_single_audit_entry_can_be_fetched_by_id(self):
        name = self.unique("get-audit")
        self.app.post("/tokens", {"name": name, "role": "viewer", "workspaces": ["*"]})
        listed = self.app.get(f"/audit?q={name}")["items"]
        self.assertTrue(listed)
        entry = self.app.get(f"/audit/{listed[0]['id']}")
        self.assertEqual(entry, listed[0])
        self.assertReply(self.app.call("GET", "/audit/999999999"), 404, "not_found")


class ListingTests(AuditCase):
    def fill(self, count: int) -> None:
        workspace = self.make_workspace()
        for number in range(count):
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": f"t{number}"})

    def test_the_newest_are_listed_newest_first_and_older_ones_follow_on_the_next_page(self):
        self.fill(210)

        first = self.entries("?page_size=200")
        older = self.entries("?page=2&page_size=200")

        self.assertEqual(len(first), 200)
        self.assertEqual([e["id"] for e in first], sorted((e["id"] for e in first), reverse=True))
        self.assertTrue(older)
        self.assertLess(older[0]["id"], first[-1]["id"])  # the next page continues where the last one ended
        self.assertEqual(len({e["id"] for e in first + older}), len(first) + len(older))

    def test_the_oldest_first_order_pages_forward(self):
        self.fill(5)
        everything = self.entries("?order=asc&page_size=500")

        page = self.entries("?order=asc&page=2&page_size=2")

        self.assertEqual([e["id"] for e in page], [everything[2]["id"], everything[3]["id"]])

    def test_a_page_size_and_exact_match_filters_narrow_the_list(self):
        self.fill(3)

        self.assertEqual(len(self.entries("?page_size=2")), 2)
        tasks = self.entries("?kind=task.created&page_size=500")
        self.assertTrue(tasks)
        self.assertEqual({e["kind"] for e in tasks}, {"task.created"})
        self.assertEqual(self.entries("?who=nobody"), [])
        self.assertEqual({e["client"] for e in self.entries("?client=service&page_size=500")}, {"service"})

    def test_the_paging_sort_and_order_must_be_in_range(self):
        for query in (
            "?order=sideways",
            "?sort=detail",
            "?page=0",
            "?page_size=0",
            "?page_size=501",
        ):
            with self.subTest(query=query):
                self.assertReply(self.app.call("GET", f"/audit{query}"), 400, "invalid_request")


class SecretTests(AuditCase):
    def test_no_secret_is_in_the_log_after_tokens_are_created_used_and_revoked(self):
        marker = self.newest_id()
        secrets = []
        for number in range(3):
            created = self.app.post(
                "/tokens", {"name": self.unique(f"s{number}"), "role": "viewer", "workspaces": ["*"]}
            )
            secrets.append(created["secret"])
            self.app.call("GET", "/workspaces", token=created["secret"])
            self.app.post(f"/tokens/{created['token']['name']}/revoke")
        secrets.append(self.app.daemon.token)

        text = json.dumps(self.since(marker))

        for secret in secrets:
            self.assertNotIn(secret, text)
