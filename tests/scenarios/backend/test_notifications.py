"""Notifications, through the Web API.

A notification is created by the backend when a Job fails, completes or is cancelled, and kept in step with the state of
a waiting Job or a configuration problem. The daemon is shared by the scenarios of a class and every
Workspace can add configuration warnings, so a scenario looks only at the notifications of its own Workspace.
"""

from __future__ import annotations

import pytest

from tests.scenarios.backend.test_jobs import JobCase
from tests.support.agents import add_agent, wait_for_job, wait_for_queue

pytestmark = pytest.mark.domain_platform


class NotificationCase(JobCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "failing-agent", "fail")

    def active(self, workspace: str, *, token: str | None = None, kind: str | None = None) -> list[dict]:
        body = self.app.call("GET", "/notifications", token=token).data
        return [
            n
            for n in body["items"]
            if n["source"].get("workspace_name") == workspace and (kind is None or n["kind"] == kind)
        ]

    def one(self, workspace: str, kind: str) -> dict:
        found = self.active(workspace, kind=kind)
        self.assertEqual(len(found), 1, f"{kind} notifications of {workspace}: {found}")
        return found[0]

    def dismiss(self, notification: dict, *, token: str | None = None):
        return self.app.call("POST", f"/notifications/{notification['id']}/dismiss", token=token)

    def failed_job(self) -> tuple[str, dict]:
        workspace = self.workspace_with_queues("failing-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        return workspace, job

    def completed_job(self) -> tuple[str, dict]:
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        return workspace, job


class FailedJobTests(NotificationCase):
    def test_a_failed_job_notifies_with_error_severity_and_a_reference_to_the_job(self):
        workspace, job = self.failed_job()

        notification = self.one(workspace, "job_failed")

        self.assertEqual((notification["severity"], notification["dismiss_policy"]), ("error", "user"))
        self.assertEqual(
            notification["source"], {"type": "job", "workspace_name": workspace, "job_number": job["number"]}
        )
        self.assertTrue(notification["created_at"])
        self.assertNotIn("message", notification)  # the screen words it from `kind`

    def test_it_stays_until_the_user_dismisses_it_and_dismissing_again_is_harmless(self):
        workspace, _ = self.failed_job()
        notification = self.one(workspace, "job_failed")
        before = self.app.get("/notifications")["active_count"]

        self.assertReply(self.dismiss(notification), 204)
        self.assertReply(self.dismiss(notification), 204)

        self.assertEqual(self.active(workspace, kind="job_failed"), [])
        self.assertEqual(self.app.get("/notifications")["active_count"], before - 1)

    def test_dismissing_is_shared_by_every_caller(self):
        workspace, _ = self.failed_job()
        other = self.app.make_token("other-browser", "viewer", ["*"])
        self.assertEqual(len(self.active(workspace, token=other, kind="job_failed")), 1)

        self.dismiss(self.one(workspace, "job_failed"))

        self.assertEqual(self.active(workspace, token=other, kind="job_failed"), [])

    def test_a_second_failure_is_a_second_notification_newest_first(self):
        workspace, first = self.failed_job()
        self.start(workspace)  # the copy runs and fails again
        wait_for_job(self.app, workspace, first["number"] + 1, "failed")

        found = self.active(workspace, kind="job_failed")

        self.assertEqual([n["source"]["job_number"] for n in found], [first["number"] + 1, first["number"]])


class FinishedJobTests(NotificationCase):
    def test_a_completed_job_is_announced_and_dismissed_by_the_user(self):
        workspace, job = self.completed_job()
        notification = self.one(workspace, "job_completed")

        self.assertEqual((notification["severity"], notification["dismiss_policy"]), ("info", "user"))
        self.assertEqual(notification["source"]["job_number"], job["number"])
        self.assertReply(self.dismiss(notification), 204)
        self.assertReply(self.dismiss(notification), 204)  # dismissing again is harmless

        self.assertEqual(self.active(workspace, kind="job_completed"), [])

    def test_a_cancelled_job_is_announced_like_a_completed_one(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "running")
        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")

        notification = self.one(workspace, "job_cancelled")

        self.assertEqual((notification["severity"], notification["dismiss_policy"]), ("info", "user"))
        self.assertReply(self.dismiss(notification), 204)
        self.assertEqual(self.active(workspace, kind="job_cancelled"), [])


class DismissRulesTests(NotificationCase):
    def test_an_unknown_notification_is_404(self):
        self.assertReply(self.app.call("POST", "/notifications/999999/dismiss"), 404, "not_found")


class StateNotificationTests(NotificationCase):
    def test_a_job_waiting_for_the_user_is_shown_until_it_is_answered_and_cannot_be_dismissed(self):
        workspace = self.workspace_with_queues("asking-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        notification = self.one(workspace, "job_user_input_required")

        self.assertEqual((notification["severity"], notification["dismiss_policy"]), ("action", "system"))
        self.assertEqual(notification["source"]["queue_number"], 1)
        self.assertReply(self.dismiss(notification), 409, "conflict")
        self.assertEqual(len(self.active(workspace, kind="job_user_input_required")), 1)

        request = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"][0]
        self.app.post(
            f"/workspaces/{workspace}/jobs/{job['number']}/requests/{request['id']}/reply", {"decision": "allow_once"}
        )
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual(self.active(workspace, kind="job_user_input_required"), [])

    def test_a_job_cancelled_while_it_waits_ends_its_waiting_notification_and_announces_the_cancel(self):
        workspace = self.workspace_with_queues("asking-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        self.assertEqual(len(self.active(workspace, kind="job_user_input_required")), 1)

        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")

        self.assertEqual(self.active(workspace, kind="job_user_input_required"), [])
        self.assertEqual(len(self.active(workspace, kind="job_cancelled")), 1)

    def test_a_configuration_warning_goes_when_the_cause_is_fixed_and_cannot_be_dismissed(self):
        workspace = self.make_workspace()
        empty_preset = self.app.post("/agent-presets", {"name": self.unique("empty-preset")})["id"]
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"preset_id": empty_preset})
        warnings = self.active(workspace, kind="configuration_issue")
        issues = {n["source"]["issue"] for n in warnings}
        self.assertEqual(issues, {"queue_preset_no_agent"})
        self.assertTrue(all(n["dismiss_policy"] == "system" for n in warnings))

        self.assertReply(self.dismiss(warnings[0]), 409, "conflict")
        preset_id = self.ensure_preset("ok-agent")
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"preset_id": preset_id})

        issues = {n["source"]["issue"] for n in self.active(workspace, kind="configuration_issue")}
        self.assertEqual(issues, set())

    def test_a_warning_that_comes_back_is_a_new_notification(self):
        preset_id = self.ensure_preset("ok-agent")
        empty_preset = self.app.post("/agent-presets", {"name": self.unique("empty-preset")})["id"]
        workspace = self.make_workspace(defaults={"job_preset": preset_id})
        self.assertEqual(
            [
                n
                for n in self.active(workspace, kind="configuration_issue")
                if n["source"]["issue"] == "queue_preset_no_agent"
            ],
            [],
        )

        self.app.patch(f"/workspaces/{workspace}/queues/1", {"preset_id": empty_preset})
        again = [
            n
            for n in self.active(workspace, kind="configuration_issue")
            if n["source"]["issue"] == "queue_preset_no_agent"
        ]

        self.assertEqual(len(again), 1)


class VisibilityTests(NotificationCase):
    def test_a_token_sees_only_the_notifications_of_its_own_workspaces_and_the_count_agrees(self):
        mine, _ = self.failed_job()
        theirs, _ = self.failed_job()
        scoped = self.app.make_token("scoped", "viewer", [mine])

        body = self.app.call("GET", "/notifications", token=scoped).data

        workspaces = {n["source"].get("workspace_name") for n in body["items"]}
        self.assertEqual(workspaces, {mine})
        self.assertEqual(body["active_count"], len(body["items"]))
        self.assertEqual(self.active(theirs, token=scoped), [])
        everything = self.app.get("/notifications")
        self.assertGreater(everything["active_count"], body["active_count"])

    def test_a_token_cannot_dismiss_what_it_cannot_see(self):
        mine, _ = self.failed_job()
        theirs, _ = self.failed_job()
        scoped = self.app.make_token("scoped-dismiss", "user", [mine])
        hidden = self.one(theirs, "job_failed")

        self.assertReply(self.dismiss(hidden, token=scoped), 404, "not_found")

        self.assertEqual(len(self.active(theirs, kind="job_failed")), 1)

    def test_a_token_scoped_to_another_workspace_sees_no_job_notification(self):
        workspace, _ = self.failed_job()
        other = self.make_workspace()
        other_tok = self.app.make_token("other-only", "user", [other])

        body = self.app.call("GET", "/notifications", token=other_tok).data

        self.assertEqual([n for n in body["items"] if n["kind"] == "job_failed"], [])
        self.assertEqual(body["active_count"], len(body["items"]))

    def test_a_token_dismisses_only_with_work_in_the_workspace(self):
        workspace, _ = self.failed_job()
        notification = self.one(workspace, "job_failed")
        reader = self.app.make_token("reader-dismiss", "viewer", [workspace])
        worker = self.app.make_token("worker-dismiss", "user", [workspace])

        self.assertEqual(len(self.active(workspace, token=reader, kind="job_failed")), 1)
        self.assertReply(self.dismiss(notification, token=reader), 403, "forbidden")
        self.assertEqual(len(self.active(workspace, kind="job_failed")), 1)
        self.assertReply(self.dismiss(notification, token=worker), 204)
        self.assertEqual(self.active(workspace, kind="job_failed"), [])

    def test_the_list_needs_a_valid_token(self):
        self.assertReply(self.app.call("GET", "/notifications", token=""), 401, "unauthorized")
        self.assertReply(self.app.call("GET", "/notifications", token="wrong"), 401, "unauthorized")
