"""Configuration problems reported as warnings.

Specification: docs/design/execution-model.md (notifications), docs/workspace-settings.md.

Each issue that exists has one active ``configuration_issue`` notification. Its ``source`` names the issue and the
Workspace to fix it in (a system-wide issue names none), which is what the Web UI turns into the place to go to. These
issues depend on every Workspace and Agent of the installation, so each test starts a daemon of its own.

``no_queue`` has no scenario: the API never lets a Workspace lose its last Queue (see ``test_queues.py``).
"""

from __future__ import annotations

import sys
import unittest

import pytest

from tests.support.app import RunningApp

pytestmark = pytest.mark.domain_platform

NO_AGENT = (None, "no_agent_registered")
NO_WORKSPACE = (None, "no_active_workspace")


class IssueCase(unittest.TestCase):
    def setUp(self) -> None:
        self.app = RunningApp()
        self.app.start()
        self.addCleanup(self.app.stop)

    def rows(self) -> list[dict]:
        listed = self.app.get("/notifications")["items"]
        return [n for n in listed if n["kind"] == "configuration_issue"]

    def issues(self) -> set[tuple[str | None, str]]:
        """The active issues as (workspace name or None, issue)."""
        return {(n["source"].get("workspace_name"), n["source"]["issue"]) for n in self.rows()}

    def assertOneRowPerIssue(self) -> None:
        rows = self.rows()
        self.assertEqual(len(rows), len(self.issues()), "an issue has more than one active notification")
        for row in rows:
            self.assertEqual(row["severity"], "warning")
            self.assertEqual(row["dismiss_policy"], "system")  # only fixing the cause ends it

    def add_agent(self, identifier: str) -> str:
        self.app.post(
            "/agent-tools",
            {
                "name": identifier,
                "display_name": identifier,
                "type": "command",
                "config": {"command": sys.executable, "options": ""},
            },
        )
        return identifier

    def remove_seeded_agents(self) -> None:
        for agent in self.app.get("/agent-tools")["items"]:
            self.app.call("DELETE", f"/agent-tools/{agent['name']}")

    def make_workspace(self, name: str, **fields) -> str:
        self.app.post("/workspaces", {"name": name, "display_name": name.upper(), **fields})
        return name


class IssuesOfANewInstallationTests(IssueCase):
    def test_a_fresh_installation_starts_clean_with_seeded_agent_presets_and_isolated_default_workspace(self):
        self.assertEqual(self.issues(), set())
        default_ws = self.app.get("/workspaces/default")
        self.assertEqual(default_ws["execution_mode"], "docker")
        self.assertEqual(default_ws["container_profile_name"], "towaflow-antigravity")
        self.assertIsNone(default_ws["work_directory"])

        tools = self.app.get("/agent-tools")["items"]
        self.assertEqual([t["name"] for t in tools], ["antigravity-cli"])
        self.assertEqual(len(tools[0]["config"]["configs"]), 6)

    def test_a_workspace_names_the_issues_to_fix_in_it(self):
        self.remove_seeded_agents()
        self.make_workspace("alpha")

        self.assertIn(("alpha", "no_work_directory"), self.issues())
        for row in self.rows():
            if row["source"].get("issue") == "no_work_directory":
                self.assertEqual(row["source"]["type"], "workspace")
                self.assertTrue(row["source"]["workspace_name"])
        system = [r for r in self.rows() if r["source"]["issue"] == "no_agent_registered"]
        self.assertEqual([r["source"]["type"] for r in system], ["system"])  # no Workspace to fix it in
        self.assertNotIn("workspace_name", system[0]["source"])


class SystemIssueVisibilityTests(IssueCase):
    def issues_for(self, token: str) -> set[tuple[str | None, str]]:
        listed = self.app.call("GET", "/notifications", token=token).data["items"]
        return {
            (n["source"].get("workspace_name"), n["source"]["issue"])
            for n in listed
            if n["kind"] == "configuration_issue"
        }

    def test_the_missing_agent_warning_is_seen_by_admin_and_not_by_user_or_viewer(self):
        self.remove_seeded_agents()
        admin = self.app.make_token("adm-agent", "admin", ["*"])
        user = self.app.make_token("user-agent", "user", ["*"])
        viewer = self.app.make_token("viewer-agent", "viewer", ["*"])

        self.assertIn(NO_AGENT, self.issues_for(admin))
        self.assertNotIn(NO_AGENT, self.issues_for(user))
        self.assertNotIn(NO_AGENT, self.issues_for(viewer))

    def test_the_no_active_workspace_warning_is_seen_by_admin_and_not_by_user_or_viewer(self):
        self.assertEqual(self.app.call("PATCH", "/workspaces/default", {"archived": True}).status, 200)
        admin = self.app.make_token("adm-ws", "admin", ["*"])
        user = self.app.make_token("user-ws", "user", ["*"])
        viewer = self.app.make_token("viewer-ws", "viewer", ["*"])

        self.assertIn(NO_WORKSPACE, self.issues_for(admin))
        self.assertNotIn(NO_WORKSPACE, self.issues_for(user))
        self.assertNotIn(NO_WORKSPACE, self.issues_for(viewer))


class WorkDirectoryIssueTests(IssueCase):
    def test_a_workspace_without_a_work_directory_warns_until_it_has_one(self):
        self.make_workspace("alpha")
        self.assertIn(("alpha", "no_work_directory"), self.issues())

        self.app.patch("/workspaces/alpha", {"work_directory": str(self.app.work_directory)})
        self.assertNotIn(("alpha", "no_work_directory"), self.issues())

        self.app.patch("/workspaces/alpha", {"work_directory": None})
        self.assertIn(("alpha", "no_work_directory"), self.issues())
        self.assertOneRowPerIssue()

    def test_a_workspace_created_with_a_work_directory_does_not_warn_and_a_blank_one_counts_as_none(self):
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        self.assertNotIn(("alpha", "no_work_directory"), self.issues())

        saved = self.app.patch("/workspaces/alpha", {"work_directory": "   "})

        self.assertIsNone(saved["work_directory"])
        self.assertIn(("alpha", "no_work_directory"), self.issues())

    def test_docker_workspace_warns_only_when_profile_references_work_dir_vars_and_reconciles_on_profile_edit(self):
        # default uses towaflow-antigravity (volume-only ${TOWAFLOW_WORK_DIR} mount is skipped): no warning.
        self.assertNotIn(("default", "no_work_directory"), self.issues())

        # Editing the profile to reference ${TOWAFLOW_WORK_DIR_NAME} in working_dir triggers the warning.
        self.app.patch(
            "/container-profiles/towaflow-antigravity",
            {
                "compose_yaml": (
                    "services:\n  agent:\n    image: alpine\n    working_dir: /workspace/${TOWAFLOW_WORK_DIR_NAME}\n"
                )
            },
        )
        self.assertIn(("default", "no_work_directory"), self.issues())

        # Editing the profile to remove the work dir variable clears the warning immediately.
        self.app.patch(
            "/container-profiles/towaflow-antigravity",
            {"compose_yaml": "services:\n  agent:\n    image: alpine\n"},
        )
        self.assertNotIn(("default", "no_work_directory"), self.issues())

        # Restoring the ${TOWAFLOW_WORK_DIR_NAME} reference brings the warning back.
        self.app.patch(
            "/container-profiles/towaflow-antigravity",
            {
                "compose_yaml": (
                    "services:\n  agent:\n    image: alpine\n    working_dir: /workspace/${TOWAFLOW_WORK_DIR_NAME}\n"
                )
            },
        )
        self.assertIn(("default", "no_work_directory"), self.issues())

        # Setting work_directory clears it.
        self.app.patch("/workspaces/default", {"work_directory": str(self.app.work_directory)})
        self.assertNotIn(("default", "no_work_directory"), self.issues())


class DefaultAgentIssueTests(IssueCase):
    def add_preset(self, agent_name: str | None = None, name: str | None = None) -> int:
        body: dict = {"name": name or f"Preset {agent_name or 'empty'}"}
        if agent_name is not None:
            body["agent_tool_name"] = agent_name
        return self.app.post("/agent-presets", body)["id"]

    def test_init_assigns_task_preset_to_default_queue_while_new_queues_start_unset(self):
        default_queue = self.app.get("/workspaces/default/queues/1")
        self.assertIsNotNone(default_queue["preset"])
        self.assertEqual(default_queue["preset"]["name"], "Task")

        extra_queue = self.app.post("/workspaces/default/queues", {"name": "Second"})
        self.assertIsNone(extra_queue["preset"])

        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        alpha_queue = self.app.get("/workspaces/alpha/queues/1")
        self.assertIsNone(alpha_queue["preset"])

    def test_the_first_agent_warns_only_for_queues_with_an_agentless_preset(self):
        # Removing the seeded agent leaves default's Task preset without an Agent Tool.
        self.remove_seeded_agents()
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))

        self.add_agent("first")

        # default Queue #1 has the Task preset (now with no Agent Tool); alpha Queue #1 has no preset (allowed).
        self.assertEqual(
            self.issues(),
            {("default", "queue_preset_no_agent")},
        )
        self.assertOneRowPerIssue()

    def test_assigning_agentless_preset_warns_and_adding_agent_or_clearing_preset_resolves_it(self):
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        agent = self.add_agent("first")
        empty_preset = self.add_preset(None, "Unwired")
        wired_preset = self.add_preset(agent, "Wired")

        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": empty_preset})
        self.assertEqual({i for i in self.issues() if i[0] == "alpha"}, {("alpha", "queue_preset_no_agent")})
        self.assertNotIn(("default", "queue_preset_no_agent"), self.issues())

        # Attaching an Agent Tool to that Preset clears the warning.
        self.app.patch(f"/agent-presets/{empty_preset}", {"agent_tool_name": agent})
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})

        # Removing the Agent Tool from the Preset brings the warning back.
        self.app.patch(f"/agent-presets/{empty_preset}", {"agent_tool_name": None})
        self.assertEqual({i for i in self.issues() if i[0] == "alpha"}, {("alpha", "queue_preset_no_agent")})

        # Switching to a wired Preset or clearing the Queue's Preset resolves it.
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": wired_preset})
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": empty_preset})
        self.assertEqual({i for i in self.issues() if i[0] == "alpha"}, {("alpha", "queue_preset_no_agent")})
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": None})
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})

    def test_deleting_a_preset_clears_queue_preset_without_warning(self):
        self.add_agent("first")
        gone = self.add_preset(None, "Gone")
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": gone})
        self.assertEqual({i for i in self.issues() if i[0] == "alpha"}, {("alpha", "queue_preset_no_agent")})

        self.assertEqual(self.app.call("DELETE", f"/agent-presets/{gone}").status, 204)

        self.assertIsNone(self.app.get("/workspaces/alpha/queues/1")["preset"])
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})
        self.assertOneRowPerIssue()

    def test_deleting_agent_used_by_queue_preset_warns_when_another_agent_remains(self):
        self.add_agent("keeper")
        gone_agent = self.add_agent("gone")
        preset = self.add_preset(gone_agent, "UsesGone")
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": preset})
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})

        self.assertEqual(self.app.call("DELETE", f"/agent-tools/{gone_agent}").status, 204)

        self.assertEqual({i for i in self.issues() if i[0] == "alpha"}, {("alpha", "queue_preset_no_agent")})
        self.assertOneRowPerIssue()

    def test_deleting_the_last_agent_goes_back_to_the_single_missing_agent_warning(self):
        self.remove_seeded_agents()
        agent = self.add_agent("only")
        preset = self.add_preset(agent)
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        self.app.patch("/workspaces/alpha/queues/1", {"preset_id": preset})

        self.assertEqual(self.app.call("DELETE", f"/agent-tools/{agent}").status, 204)

        self.assertEqual(self.issues(), {NO_AGENT})  # one warning, not one per queue
        self.assertOneRowPerIssue()


class ActiveWorkspaceIssueTests(IssueCase):
    def test_an_archived_workspace_has_no_warnings_and_gets_them_back_when_restored(self):
        self.make_workspace("alpha")
        self.assertIn(("alpha", "no_work_directory"), self.issues())

        self.app.patch("/workspaces/alpha", {"archived": True})
        self.assertFalse({i for i in self.issues() if i[0] == "alpha"})

        self.app.patch("/workspaces/alpha", {"archived": False})
        self.assertIn(("alpha", "no_work_directory"), self.issues())
        self.assertOneRowPerIssue()

    def test_having_no_active_workspace_is_a_warning_of_its_own(self):
        self.make_workspace("alpha", work_directory=str(self.app.work_directory))
        for name in ("alpha", "default"):
            self.assertEqual(self.app.call("PATCH", f"/workspaces/{name}", {"archived": True}).status, 200)

        self.assertEqual(self.issues(), {NO_WORKSPACE})  # no Workspace issues and no Agent warning on top of it

        self.app.patch("/workspaces/alpha", {"archived": False})
        self.assertNotIn(NO_WORKSPACE, self.issues())

        self.app.patch("/workspaces/alpha", {"archived": True})  # none is active again
        self.assertIn(NO_WORKSPACE, self.issues())
        self.make_workspace("beta", work_directory=str(self.app.work_directory))  # a new Workspace ends it too
        self.assertNotIn(NO_WORKSPACE, self.issues())


class IssueStabilityTests(IssueCase):
    def test_repeating_an_operation_never_duplicates_a_warning(self):
        self.make_workspace("alpha")
        before = len(self.rows())

        for _ in range(3):
            self.app.patch("/workspaces/alpha", {"display_name": "Same warning"})
            self.app.patch("/workspaces/alpha", {"work_directory": None})

        self.assertEqual(len(self.rows()), before)
        self.assertOneRowPerIssue()

    def test_a_warning_cannot_be_dismissed_by_a_person(self):
        self.make_workspace("alpha")
        warning = self.rows()[0]

        reply = self.app.call("POST", f"/notifications/{warning['id']}/dismiss")

        self.assertEqual((reply.status, reply.error_code), (409, "conflict"))
        self.assertEqual(len(self.rows()), len(self.issues()))  # still there

    def test_the_warnings_are_checked_again_when_the_daemon_starts(self):
        self.make_workspace("alpha")
        self.add_agent("first")
        before = self.issues()

        self.app.daemon.stop()
        self.app.daemon.start()

        self.assertEqual(self.issues(), before)  # the same issues, and not a second row for each
        self.assertOneRowPerIssue()
