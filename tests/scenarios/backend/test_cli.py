"""The command line against a real daemon.

Specification: docs/cli.md. Every test runs ``towaflow`` as a subprocess, as a person at a terminal would, and
compares what it prints and its exit status with what the Web API then reports. Setup, the Daemon commands and the
configuration are in ``test_cli_setup.py``.
"""

from __future__ import annotations

import json
import re

import pytest

from tests.support.agents import add_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase
from tests.support.cli import CliCase
from tests.support.levels import deep

pytestmark = pytest.mark.domain_platform

APPROVED_COMMANDS = (
    "init",
    "mcp",
    "doctor",
    "start",
    "restart",
    "stop",
    "status",
    "workspace",
    "task",
    "queue",
    "logs",
)


@deep
class CliBackendCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "hanging-agent", "hang")

    def cli(self, *args: str, stdin: str | None = None):
        return self.app.cli(*args, stdin=stdin)

    def cli_json(self, *args: str):
        done = self.app.cli("--json", *args)
        self.assertEqual(done.code, 0, done.err)
        return json.loads(done.out)

    def workspace_with_agent(self, agent: str = "ok-agent") -> str:
        return self.make_workspace(defaults={"job_agent": agent})

    def write_file(self, name: str, text: str) -> str:
        path = self.app.work_directory / name
        path.write_text(text, encoding="utf-8")
        return str(path)


class CommandSurfaceTests(CliBackendCase):
    def test_help_lists_the_approved_commands_and_nothing_else(self):
        done = self.cli("--help")

        self.assertEqual(done.code, 0)
        listed = re.findall(r"^\s{4}(\w+)\s", done.out.split("<command>", 1)[1].split("options:")[0], re.MULTILINE)
        self.assertEqual(sorted(listed), sorted(APPROVED_COMMANDS))
        for command in ("task", "queue", "workspace", "logs"):
            self.assertEqual(self.cli(command, "--help").code, 0, command)

    def test_version_prints_the_installed_version(self):
        done = self.cli("--version")

        self.assertEqual(done.code, 0)
        self.assertRegex(done.out.strip(), r"^towaflow \S+$")

    def test_a_task_or_queue_command_without_a_workspace_is_a_usage_error(self):
        for command in (
            ("task", "list"),
            ("task", "show", "1"),
            ("task", "import", "-"),
            ("queue", "list"),
            ("queue", "status"),
        ):
            with self.subTest(command=command):
                done = self.cli(*command)
                self.assertEqual(done.code, 2)
                self.assertTrue(done.err.startswith("error:"), done.err)

    def test_input_the_cli_cannot_accept_is_a_usage_error(self):
        workspace = self.workspace_with_agent()
        for command in (
            ("nonsense",),
            ("-p", workspace, "task", "show", "abc"),
            ("-p", workspace, "queue", "add", "abc"),
            ("--workspace", workspace, "task", "list"),  # only the short form exists
            ("clean",),  # there is no clean command
            ("logs", "1"),
            ("-p", workspace, "task", "list", "--status"),
            ("start", "--background"),  # only the short form -d exists
            ("-p", workspace, "task", "import", "-", "--yes"),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.cli(*command).code, 2)

    def test_a_number_may_carry_its_label_but_only_the_label_of_its_own_kind(self):
        workspace = self.workspace_with_agent()
        self.cli("-p", workspace, "task", "import", "-", "--title", "Labelled", stdin="body\n")
        self.cli("-p", workspace, "queue", "add", "TASK#1")  # the label the commands print

        for command in (("task", "show", "TASK#1"), ("task", "show", "task#1"), ("queue", "add", "TASK#1")):
            with self.subTest(command=command):
                self.assertEqual(self.cli("-p", workspace, *command).code, 0)
        for command in (("task", "show", "JOB#1"), ("queue", "add", "JOB#1"), ("queue", "remove", "TASK#1")):
            with self.subTest(command=command):
                done = self.cli("-p", workspace, *command)
                self.assertEqual(done.code, 2)
                self.assertTrue(done.err.startswith("error:"), done.err)
                self.assertIn("must be written", done.err)  # the message says what is accepted
        self.assertEqual(self.cli("-p", workspace, "queue", "remove", "JOB#1").code, 0)

    def test_the_cli_has_no_commands_for_what_belongs_to_the_web_ui(self):
        for command in ("agent", "workflow", "chat", "token", "audit", "settings"):
            with self.subTest(command=command):
                self.assertEqual(self.cli(command, "list").code, 2)


class WorkspaceCommandTests(CliBackendCase):
    def test_workspace_list_shows_active_workspaces_and_json_matches_the_api(self):
        active, archived = self.make_workspace(), self.make_workspace()
        self.app.patch(f"/workspaces/{archived}", {"archived": True})

        table = self.cli("workspace", "list")

        self.assertEqual(table.code, 0)
        self.assertIn(active, table.out)
        self.assertNotIn(archived, table.out)
        self.assertEqual(self.cli_json("workspace", "list"), self.app.get("/workspaces")["items"])


class TaskCommandTests(CliBackendCase):
    def test_import_makes_a_todo_task_whose_content_is_the_file_and_whose_title_is_the_first_line(self):
        workspace = self.workspace_with_agent()
        text = "## **Add archive UI**\n\nBody with details.\n"

        done = self.cli("-p", workspace, "task", "import", self.write_file("a.md", text))

        self.assertEqual(done.code, 0, done.err)
        self.assertIn("TASK#1", done.out)
        task = self.app.get(f"/workspaces/{workspace}/tasks/1")
        self.assertEqual((task["content"], task["title"], task["status"]), (text, "Add archive UI", "todo"))

    def test_the_title_option_wins_and_stdin_can_be_the_source(self):
        workspace = self.workspace_with_agent()

        done = self.cli("-p", workspace, "task", "import", "-", "--title", "From a pipe", stdin="first line\nsecond\n")

        self.assertEqual(done.code, 0, done.err)
        task = self.app.get(f"/workspaces/{workspace}/tasks/1")
        self.assertEqual((task["title"], task["content"]), ("From a pipe", "first line\nsecond\n"))

    def test_a_title_taken_from_the_text_skips_blank_lines_and_is_limited_to_80_characters(self):
        workspace = self.workspace_with_agent()

        self.cli("-p", workspace, "task", "import", "-", stdin="\n\n- " + "x" * 120 + "\nbody\n")

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/1")["title"], "x" * 80)

    def test_list_filters_by_status_and_json_matches_the_api(self):
        workspace = self.workspace_with_agent()
        for index in range(2):
            self.cli("-p", workspace, "task", "import", "-", stdin=f"task {index}\n")
        self.app.patch(f"/workspaces/{workspace}/tasks/2", {"status": "in_progress"})

        everything = self.cli("-p", workspace, "task", "list")
        working = self.cli("-p", workspace, "task", "list", "--status", "in_progress")

        self.assertEqual((everything.code, working.code), (0, 0))
        self.assertIn("task 0", everything.out)
        self.assertIn("task 1", everything.out)
        self.assertIn("task 1", working.out)
        self.assertNotIn("task 0", working.out)
        self.assertEqual(
            self.cli_json("-p", workspace, "task", "list"), self.app.get(f"/workspaces/{workspace}/tasks")["items"]
        )

    def test_show_displays_the_task_and_the_latest_job(self):
        workspace = self.workspace_with_agent()
        self.cli("-p", workspace, "task", "import", "-", "--title", "Show me", stdin="the body\n")
        self.cli("-p", workspace, "queue", "add", "1")

        done = self.cli("-p", workspace, "task", "show", "1")

        self.assertEqual(done.code, 0, done.err)
        for expected in ("TASK#1", "Show me", "todo", "the body", "JOB#1"):
            self.assertIn(expected, done.out)
        self.assertEqual(
            self.cli_json("-p", workspace, "task", "show", "1"), self.app.get(f"/workspaces/{workspace}/tasks/1")
        )

    def test_an_unknown_workspace_or_task_is_an_operational_error_with_the_api_message(self):
        workspace = self.workspace_with_agent()
        for command in (
            ("-p", "no-such-workspace", "task", "list"),
            ("-p", workspace, "task", "show", "99"),
            ("-p", "no-such-workspace", "task", "import", "-"),
        ):
            with self.subTest(command=command):
                done = self.cli(*command, stdin="text\n")
                self.assertEqual(done.code, 1)
                self.assertTrue(done.err.startswith("error:"), done.err)
                self.assertNotIn("Traceback", done.err)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks")["items"], [])

    def test_a_missing_file_is_an_error_and_nothing_is_created(self):
        workspace = self.workspace_with_agent()

        done = self.cli("-p", workspace, "task", "import", str(self.app.work_directory / "absent.md"))

        self.assertNotEqual(done.code, 0)
        self.assertTrue(done.err.startswith("error:"), done.err)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks")["items"], [])


class QueueCommandTests(CliBackendCase):
    def import_task(self, workspace: str, title: str) -> int:
        self.cli("-p", workspace, "task", "import", "-", "--title", title, stdin="work\n")
        return max(t["number"] for t in self.app.get(f"/workspaces/{workspace}/tasks")["items"])

    def test_add_puts_a_job_at_the_end_of_the_queue_and_list_shows_the_unfinished_ones_in_order(self):
        workspace = self.workspace_with_agent()
        first, second = self.import_task(workspace, "first"), self.import_task(workspace, "second")

        added = [self.cli("-p", workspace, "queue", "add", str(number)) for number in (first, second)]

        self.assertEqual([a.code for a in added], [0, 0])
        jobs = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual([(j["task_number"], j["state"]) for j in jobs], [(first, "queued"), (second, "queued")])
        listed = self.cli("-p", workspace, "queue", "list")
        self.assertLess(listed.out.index("TASK#1"), listed.out.index("TASK#2"))
        self.assertEqual(
            [j["number"] for j in self.cli_json("-p", workspace, "queue", "list")], [j["number"] for j in jobs]
        )

    def test_status_reports_the_state_the_api_reports(self):
        workspace = self.workspace_with_agent()
        self.cli("-p", workspace, "queue", "add", str(self.import_task(workspace, "wait")))

        status = self.cli_json("-p", workspace, "queue", "status")

        self.assertEqual(
            (status["state"], status["waiting_count"], status["running_job_number"]),
            ("stopped", 1, None),
        )
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")
        self.assertEqual(self.cli("-p", workspace, "queue", "status").code, 0)

    def test_start_runs_the_queue_asynchronously_and_the_job_completes(self):
        workspace = self.workspace_with_agent("ok-agent")
        self.cli("-p", workspace, "queue", "add", str(self.import_task(workspace, "run")))

        done = self.cli("-p", workspace, "queue", "start")

        self.assertEqual(done.code, 0, done.err)
        wait_for_job(self.app, workspace, 1, "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(self.cli_json("-p", workspace, "queue", "list"), [])  # only unfinished Jobs are listed

    def test_cancel_stops_the_current_job_and_does_nothing_without_one(self):
        workspace = self.workspace_with_agent("hanging-agent")
        self.assertEqual(self.cli("-p", workspace, "queue", "cancel").code, 0)  # no current Job: nothing happens
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")
        self.cli("-p", workspace, "queue", "add", str(self.import_task(workspace, "hang")))
        self.cli("-p", workspace, "queue", "start")
        self.addCleanup(lambda: self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel"))
        wait_for_job(self.app, workspace, 1, "running")

        done = self.cli("-p", workspace, "queue", "cancel")

        self.assertEqual(done.code, 0, done.err)
        wait_for_job(self.app, workspace, 1, "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")

    def test_remove_deletes_a_waiting_job_and_the_jobs_behind_it_move_up(self):
        workspace = self.workspace_with_agent()
        first, second, third = (self.import_task(workspace, name) for name in ("first", "second", "third"))
        for number in (first, second, third):
            self.cli("-p", workspace, "queue", "add", str(number))
        self.app.patch(f"/workspaces/{workspace}/jobs/3", {"state": "on_hold"})

        done = self.cli("-p", workspace, "queue", "remove", "2")

        self.assertEqual(done.code, 0, done.err)
        self.assertIn("JOB#2 deleted", done.out)
        self.assertEqual(self.app.call("GET", f"/workspaces/{workspace}/jobs/2").status, 404)
        waiting = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual([(j["number"], j["queue_position"]) for j in waiting], [(1, 0), (3, 1)])

    def test_remove_refuses_a_job_that_ran_or_does_not_exist(self):
        workspace = self.workspace_with_agent("ok-agent")
        self.cli("-p", workspace, "queue", "add", str(self.import_task(workspace, "run")))
        self.cli("-p", workspace, "queue", "start")
        wait_for_job(self.app, workspace, 1, "completed")

        for number in ("1", "99"):
            with self.subTest(job=number):
                done = self.cli("-p", workspace, "queue", "remove", number)
                self.assertEqual(done.code, 1)
                self.assertTrue(done.err.startswith("error:"), done.err)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/1")["state"], "completed")

    def test_remove_refuses_a_running_job_and_leaves_it_running(self):
        workspace = self.workspace_with_agent("hanging-agent")
        self.cli("-p", workspace, "queue", "add", str(self.import_task(workspace, "hang")))
        self.cli("-p", workspace, "queue", "start")
        wait_for_job(self.app, workspace, 1, "running")
        self.addCleanup(self.cli, "-p", workspace, "queue", "cancel")

        done = self.cli("-p", workspace, "queue", "remove", "1")

        self.assertEqual(done.code, 1)
        self.assertTrue(done.err.startswith("error:"), done.err)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/1")["state"], "running")

    def test_a_workspace_with_more_than_one_queue_is_refused_and_nothing_changes(self):
        workspace = self.workspace_with_agent()
        number = self.import_task(workspace, "two queues")
        self.app.post(f"/workspaces/{workspace}/queues", {"name": "Second"})

        for command in (("queue", "add", str(number)), ("queue", "list"), ("queue", "status"), ("queue", "start")):
            with self.subTest(command=command):
                done = self.cli("-p", workspace, *command)
                self.assertEqual(done.code, 1)
                self.assertTrue(done.err.startswith("error:"), done.err)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs")["items"], [])


@deep
class WithoutADaemonTests(CliCase):
    def test_a_business_command_fails_with_the_documented_message_and_touches_nothing(self):
        self.assertEqual(self.cli("init").code, 0)
        before = sorted(p.name for p in self.home.iterdir())
        database = (self.home / "towaflow.db").read_bytes()

        for command in (("workspace", "list"), ("-p", "default", "task", "list"), ("-p", "default", "queue", "status")):
            with self.subTest(command=command):
                done = self.cli(*command)
                self.assertEqual(done.code, 1)
                self.assertEqual(done.err.strip(), "error: daemon is not running; start it with 'towaflow start'")
                self.assertEqual(done.out, "")

        # the CLI never falls back to the Database
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), before)
        self.assertEqual((self.home / "towaflow.db").read_bytes(), database)

    def test_a_business_command_does_not_even_create_the_home(self):
        done = self.cli("workspace", "list")

        self.assertEqual(done.code, 1)
        self.assertFalse(self.home.exists())
