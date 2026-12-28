"""The change stream, through ``GET /api/v1/events``.

An open screen learns that something changed from this stream and reads the area again; the stream carries no
data. What a client is told depends on what its token may read.
"""

from __future__ import annotations

import time

import pytest

from tests.support.agents import add_agent, add_workflow
from tests.support.app import BackendCase, RunningApp, grants
from tests.support.events import EventStream
from tests.support.levels import deep

pytestmark = pytest.mark.domain_platform


class ChangeStreamTests(BackendCase):
    def test_the_stream_says_hello_and_then_names_the_workspace_and_area_that_changed(self):
        workspace = self.make_workspace()

        with EventStream(self.app) as stream:
            self.assertEqual(stream.status, 200)
            name, data = stream.next_event()
            self.assertEqual(name, "hello")
            self.assertIn("revision", data)
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": "One"})

            change = stream.next_change()

        self.assertEqual(change["workspace"], workspace)
        self.assertIn("tasks", change["areas"])

    def test_changes_made_close_together_arrive_as_one_event_per_workspace(self):
        workspace = self.make_workspace()

        with EventStream(self.app) as stream:
            stream.next_event()
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": "One"})
            self.app.post(f"/workspaces/{workspace}/chats", {"title": "Chat"})
            seen: set[str] = set()
            events = 0
            while not {"tasks", "chats"} <= seen:
                change = stream.next_change()
                events += 1
                seen |= set(change["areas"])

        self.assertEqual(events, 1, "both changes should have been sent in one event")

    def test_each_kind_of_write_names_its_areas_and_a_job_also_touches_its_task(self):
        agent = add_agent(self.app, self.unique("agent"), "ok")
        workspace = self.make_workspace(defaults={"job_preset": self.ensure_preset(agent)})
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Run me"})

        def announced(write) -> set[str]:
            with EventStream(self.app) as stream:
                stream.next_event()
                write()
                return {
                    area
                    for change in stream.changes_until_quiet(0.5)
                    if change["workspace"] == workspace
                    for area in change["areas"]
                }

        self.assertEqual(
            announced(lambda: self.app.post(f"/workspaces/{workspace}/chats", {"title": "Chat"})), {"chats"}
        )
        self.assertEqual(
            announced(lambda: self.app.post(f"/workspaces/{workspace}/queues", {"name": "Other"})), {"queues"}
        )
        self.assertEqual(
            announced(lambda: add_workflow(self.app, workspace, self.unique("flow"))), {"workflows"}
        )  # a Workflow belongs to its Workspace, so only that Workspace is told
        self.assertEqual(
            announced(
                lambda: self.app.post(
                    f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1}
                )
            ),
            {"jobs", "tasks"},
        )

    def test_a_token_is_told_only_about_the_workspaces_it_may_read_and_no_admin_change(self):
        mine, other = self.make_workspace("mine"), self.make_workspace("other")
        token = self.app.make_token("mine-only", "viewer", [mine])

        with EventStream(self.app, token) as stream:
            stream.next_event()
            self.app.post(f"/workspaces/{other}/tasks", {"title": "Not for this token"})
            self.app.make_token(self.unique("hidden-tok"), "viewer", ["*"])  # admin-only tokens/audit change
            self.app.post(f"/workspaces/{mine}/chats", {"title": "Also its Workspace"})
            self.app.post(f"/workspaces/{mine}/tasks", {"title": "For this token"})

            changes = stream.changes_until_quiet()

        self.assertEqual({c["workspace"] for c in changes}, {mine})
        self.assertEqual({a for c in changes for a in c["areas"]}, {"chats", "tasks"})

    def test_admin_areas_reach_only_admin_while_shared_definitions_reach_all(self):
        viewer = self.app.make_token(self.unique("view-only"), "viewer", ["*"])
        admin = self.app.make_token(self.unique("adm-only"), "admin", ["*"])

        with EventStream(self.app, viewer) as viewers, EventStream(self.app, admin) as admins:
            viewers.next_event()
            admins.next_event()
            add_agent(self.app, self.unique("agent"), "ok")

            seen = {
                "viewer": {a for c in viewers.changes_until_quiet() for a in c["areas"]} - {"notifications"},
                "admin": {a for c in admins.changes_until_quiet() for a in c["areas"]} - {"notifications"},
            }

        self.assertEqual(seen, {"viewer": {"definitions"}, "admin": {"definitions", "audit"}})

    def test_using_a_token_is_not_a_change(self):
        token = self.app.make_token("reader", "viewer", ["*"])

        with EventStream(self.app) as stream:
            stream.next_event()
            stream.changes_until_quiet(0.5)  # what creating the token itself announced
            self.assertReply(self.app.call("GET", "/workspaces", token=token), 200)  # stamps the token's last use

            self.assertEqual(stream.changes_until_quiet(1.0), [])

    def test_too_many_open_streams_are_refused_and_a_closed_one_makes_room(self):
        streams = [EventStream(self.app) for _ in range(32)]
        try:
            refused = EventStream(self.app)
            self.assertEqual(refused.status, 429)
            refused.close()
            streams.pop().close()
            self.app.wait_until(lambda: self.opens_one(), "a closed stream to make room")
        finally:
            for stream in streams:
                stream.close()

    def opens_one(self) -> bool:
        stream = EventStream(self.app)
        try:
            return stream.status == 200
        finally:
            stream.close()

    def test_the_stream_is_refused_to_a_token_that_may_not_read(self):
        with EventStream(self.app, "not-a-token") as stream:
            self.assertEqual(stream.status, 401)

    def test_shutdown_does_not_wait_for_open_streams(self):
        with RunningApp(subprocess=True) as app:
            stream = EventStream(app)
            stream.next_event()

            started = time.monotonic()
            app.stop()
            took = time.monotonic() - started
            stream.close()

        self.assertLess(took, 10, "the Daemon waited for an open stream before it stopped")


@deep
class StreamEndsTests(BackendCase):
    def test_the_stream_ends_when_its_token_is_revoked(self):
        name = self.unique("short")
        created = self.app.post("/tokens", {"name": name, **grants(workspaces={"*": "read"})})
        workspace = self.make_workspace()

        with EventStream(self.app, created["secret"]) as stream:
            stream.next_event()
            self.app.post(f"/tokens/{name}/revoke")
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Wakes the stream"})

            # the server notices at the next change or keep-alive: the stream ends instead of going on for a dead token
            for _ in range(3):
                if stream.next_event(timeout=30) is None:
                    break
            else:
                self.fail("the stream of a revoked token stayed open")
