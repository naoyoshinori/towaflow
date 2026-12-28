"""Agents and Workflows, through the Web API.

Specification: docs/agent-tools.md, docs/workflows.md, docs/design/web-api.md.
"""

from __future__ import annotations

import os
import stat
import sys

import pytest

from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_catalog, pytest.mark.domain_work]


class DefinitionCase(BackendCase):
    """Helpers shared by the Agent and the Workflow scenarios."""

    kind = ""  # "agent-tools" or "workflows"
    preview_kind = "command"  # what a preview checks by default: a Command Agent or a Workflow

    def body(self, identifier: str, *, config: dict | None = None, **fields) -> dict:
        base_config = {"command": sys.executable, "options": "-c pass", **(config or {})}
        return {
            "name": identifier,
            "display_name": identifier.upper(),
            "type": "command",
            "config": base_config,
            **fields,
        }

    def preview_path(self) -> str:
        return f"/{self.kind}/preview"

    def preview(self, options: str, *, kind: str | None = None, command: str | None = None) -> dict:
        reply = self.assertReply(
            self.app.call(
                "POST",
                self.preview_path(),
                {"command": command or sys.executable, "options": options, "kind": kind or self.preview_kind},
            ),
            200,
        )
        return reply.data

    def arguments(self, options: str, **kwargs) -> list[str]:
        """The arguments the command would get, without the command itself."""
        shown = self.preview(options, **kwargs)
        self.assertTrue(shown["ok"], shown["message"])
        return shown["arguments"][1:]


class AgentLifecycleTests(DefinitionCase):
    kind = "agent-tools"

    def test_an_agent_is_registered_read_replaced_and_deleted(self):
        identifier = self.unique("agent")

        created = self.assertReply(self.app.call("POST", "/agent-tools", self.body(identifier)), 201).data
        self.assertEqual(
            (created["name"], created["display_name"], created["type"]), (identifier, identifier.upper(), "command")
        )
        self.assertNotIn("id", created)
        self.assertEqual(created["version"], 1)
        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["config"]["options"], "-c pass")
        self.assertIn(identifier, [a["name"] for a in self.app.get("/agent-tools")["items"]])

        replaced = self.assertReply(
            self.app.call("PATCH", f"/agent-tools/{identifier}", self.body(identifier, display_name="Renamed")), 200
        ).data
        self.assertEqual(replaced["display_name"], "Renamed")
        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["display_name"], "Renamed")

        self.assertReply(self.app.call("DELETE", f"/agent-tools/{identifier}"), 204)
        self.assertReply(self.app.call("GET", f"/agent-tools/{identifier}"), 404, "not_found")
        self.assertReply(self.app.call("DELETE", f"/agent-tools/{identifier}"), 404, "not_found")

    def test_the_identifier_is_fixed_after_creation_and_cannot_repeat(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))

        self.assertReply(self.app.call("POST", "/agent-tools", self.body(identifier)), 409, "conflict")
        self.assertReply(
            self.app.call("PATCH", f"/agent-tools/{identifier}", self.body(self.unique("other"))),
            400,
            "invalid_request",
        )
        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["name"], identifier)

    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        identifier = self.unique("agent")
        body = self.body(identifier, display_name=" ", config={"command": "/no/such/program", "options": '"unclosed'})

        reply = self.assertReply(self.app.call("POST", "/agent-tools", body), 400, "invalid_request")

        self.assertEqual(self.field_names(reply), ["display_name", "config.command", "config.options"])
        self.assertReply(self.app.call("GET", f"/agent-tools/{identifier}"), 404, "not_found")
        taken = self.unique("agent")
        self.app.post("/agent-tools", self.body(taken))
        again = self.body(
            taken, display_name="", config={"command": "/no/such/program"}
        )  # a duplicate with other problems: 400
        reply = self.assertReply(self.app.call("POST", "/agent-tools", again), 400, "invalid_request")
        self.assertCountEqual(self.field_names(reply), ["name", "display_name", "config.command"])

    def test_a_duplicate_identifier_alone_is_a_conflict_on_that_field(self):
        taken = self.unique("agent")
        self.app.post("/agent-tools", self.body(taken))

        reply = self.assertReply(self.app.call("POST", "/agent-tools", self.body(taken)), 409, "conflict")

        self.assertEqual(self.field_names(reply), ["name"])

    def test_a_check_that_depends_on_the_type_is_skipped_when_the_type_is_invalid(self):
        body = self.body(self.unique("agent"), type="unknown", config={"options": '"unclosed'})

        reply = self.assertReply(self.app.call("POST", "/agent-tools", body), 400, "invalid_request")

        self.assertIn("type", reply.data["error"]["message"])
        # no misleading option errors
        self.assertNotIn("options", str(reply.data))

    def test_a_replacement_reports_every_problem_and_changes_nothing(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))

        reply = self.assertReply(
            self.app.call(
                "PATCH",
                f"/agent-tools/{identifier}",
                self.body(identifier, display_name="", config={"command": "/no/such/program"}),
            ),
            400,
            "invalid_request",
        )

        self.assertEqual(self.field_names(reply), ["display_name", "config.command"])
        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["display_name"], identifier.upper())

    def test_an_unknown_agent_is_404(self):
        self.assertReply(self.app.call("GET", "/agent-tools/ghost"), 404, "not_found")
        self.assertReply(self.app.call("PATCH", "/agent-tools/ghost", self.body("ghost")), 404, "not_found")
        self.assertReply(self.app.call("DELETE", "/agent-tools/ghost"), 404, "not_found")

    def test_identifier_type_and_required_fields_are_validated(self):
        for fields, label in (
            ({"name": "Bad Identifier"}, "identifier characters"),
            ({"type": "unknown"}, "type"),
            ({"unknown_field": 1}, "unknown field"),
        ):
            with self.subTest(label):
                body = {**self.body(self.unique("agent")), **fields}
                self.assertReply(self.app.call("POST", "/agent-tools", body), 400, "invalid_request")
        incomplete = self.body(self.unique("agent"))
        del incomplete["config"]["command"]
        self.assertReply(self.app.call("POST", "/agent-tools", incomplete), 400, "invalid_request")


class AgentCommandCheckTests(DefinitionCase):
    kind = "agent-tools"

    def test_a_command_that_is_missing_or_not_executable_is_refused(self):
        plain_file = self.app.work_directory / "not-executable"
        plain_file.write_text("#!/bin/sh\n")
        plain_file.chmod(0o644)
        for command in (str(self.app.work_directory / "absent"), str(plain_file), "no-such-command-towaflow"):
            with self.subTest(command=command):
                identifier = self.unique("agent")
                self.assertReply(
                    self.app.call("POST", "/agent-tools", self.body(identifier, config={"command": command})),
                    400,
                    "invalid_request",
                )
                self.assertReply(self.app.call("GET", f"/agent-tools/{identifier}"), 404)  # not saved

    def test_an_executable_file_and_a_bare_name_found_in_the_path_are_accepted(self):
        script = self.app.work_directory / "runnable"
        script.write_text("#!/bin/sh\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        bare = os.path.basename(sys.executable)
        self.assertTrue(
            any(
                os.access(os.path.join(directory, bare), os.X_OK) for directory in os.environ["PATH"].split(os.pathsep)
            ),
            "the test needs the interpreter's name on the PATH",
        )

        for command in (str(script), bare):
            with self.subTest(command=command):
                body = self.body(self.unique("agent"), config={"command": command})
                self.assertReply(self.app.call("POST", "/agent-tools", body), 201)

    def test_a_replacement_that_breaks_the_command_check_changes_nothing(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))

        self.assertReply(
            self.app.call(
                "PATCH", f"/agent-tools/{identifier}", self.body(identifier, config={"command": "/no/such/command"})
            ),
            400,
            "invalid_request",
        )

        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["config"]["command"], sys.executable)


class AgentOptionsTests(DefinitionCase):
    kind = "agent-tools"

    def test_options_are_stored_exactly_as_typed(self):
        typed = "run   --name 'my agent'\n\t--path=C:\\tools\\agent.exe   \n"
        identifier = self.unique("agent")

        self.app.post("/agent-tools", self.body(identifier, config={"options": typed}))

        self.assertEqual(self.app.get(f"/agent-tools/{identifier}")["config"]["options"], typed)

    def test_spaces_and_line_breaks_both_separate_arguments(self):
        self.assertEqual(self.arguments("run --session abc"), ["run", "--session", "abc"])
        self.assertEqual(self.arguments("run\n--session\n\nabc"), ["run", "--session", "abc"])

    def test_quotes_keep_a_value_together_and_may_sit_inside_a_word(self):
        self.assertEqual(self.arguments("--name 'my agent'"), ["--name", "my agent"])
        self.assertEqual(self.arguments('--name "my agent"'), ["--name", "my agent"])
        self.assertEqual(self.arguments('--name="a b"'), ["--name=a b"])
        self.assertEqual(self.arguments('a "" b'), ["a", "", "b"])  # an empty argument

    def test_inside_double_quotes_only_a_quote_and_a_backslash_can_be_escaped(self):
        self.assertEqual(self.arguments(r'"say \"hi\""'), ['say "hi"'])
        self.assertEqual(self.arguments(r'"back\\slash"'), ["back\\slash"])
        self.assertEqual(self.arguments(r"C:\tools\agent.exe"), [r"C:\tools\agent.exe"])  # a path works as typed

    def test_there_is_no_shell(self):
        self.assertEqual(self.arguments("$HOME * | > ; && `date`"), ["$HOME", "*", "|", ">", ";", "&&", "`date`"])

    def test_an_unclosed_quote_or_a_line_break_in_quotes_is_refused_on_save_and_shown_by_the_preview(
        self,
    ):
        for options in ("-c 'unclosed", 'say "two\nlines"'):
            with self.subTest(options=options):
                identifier = self.unique("agent")
                self.assertReply(
                    self.app.call("POST", "/agent-tools", self.body(identifier, config={"options": options})),
                    400,
                    "invalid_request",
                )
                self.assertReply(self.app.call("GET", f"/agent-tools/{identifier}"), 404)
                shown = self.preview(options)
                self.assertFalse(shown["ok"])
                self.assertTrue(shown["message"])
                self.assertIsNone(shown["arguments"])

    def test_a_variable_is_replaced_after_the_split_and_stays_one_argument(self):
        shown = self.preview("run --session ses_{{ session_id }} {{ prompt }} {{ work_directory }}")

        self.assertTrue(shown["ok"])
        command, *rest = shown["arguments"]
        self.assertEqual(command, sys.executable)
        self.assertEqual(len(rest), 5)  # run, --session, ses_..., the prompt, the work directory
        self.assertTrue(rest[2].startswith("ses_") and "{{" not in rest[2])
        self.assertIn(" ", rest[3])  # the example prompt has spaces and is still one argument
        self.assertNotIn("{{", " ".join(rest))

    def test_a_preview_kind_that_no_longer_exists_is_refused_not_a_server_error(self):
        for kind in ("new", "resume", "title", "session", "workflow", "nope"):
            with self.subTest(kind=kind):
                reply = self.app.call(
                    "POST", "/agent-tools/preview", {"command": sys.executable, "options": "", "kind": kind}
                )
                self.assertReply(reply, 400, "invalid_request")

    def test_an_unknown_variable_is_refused(self):
        for options in ("{{ nope }}", "{{ prompt_file }}"):
            with self.subTest(options=options):
                identifier = self.unique("agent")
                self.assertReply(
                    self.app.call("POST", "/agent-tools", self.body(identifier, config={"options": options})),
                    400,
                    "invalid_request",
                )
                self.assertFalse(self.preview(options)["ok"])

    def test_command_agent_stores_only_command_and_options_and_refuses_resume_fields(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))

        saved = self.app.get(f"/agent-tools/{identifier}")
        self.assertEqual(set(saved["config"]), {"command", "options"})
        self.assertNotIn("get_title_command", saved)
        self.assertNotIn("get_session_command", saved)

        for cfg in (
            {"resume_command": sys.executable},
            {"resume_options": "--resume {{ session_id }}"},
        ):
            with self.subTest(config=cfg):
                self.assertReply(
                    self.app.call("POST", "/agent-tools", self.body(self.unique("agent"), config=cfg)),
                    400,
                    "invalid_request",
                )


class AcpAgentTests(DefinitionCase):
    kind = "agent-tools"

    def acp(self, *, config: dict | None = None, **fields) -> dict:
        identifier = fields.pop("name", None) or self.unique("agent")
        agent_type = fields.pop("type", "acp")
        return self.body(identifier, type=agent_type, config=config, **fields)

    def test_an_acp_agent_takes_only_the_command_and_options(self):
        created = self.assertReply(
            self.app.call("POST", "/agent-tools", self.acp(config={"options": "acp --flag"})), 201
        ).data

        self.assertEqual(created["type"], "acp")
        self.assertNotIn("resume_command", created["config"])

    def test_template_variables_and_a_resume_command_are_refused(self):
        for cfg in (
            {"options": "{{ prompt }}"},
            {"options": "acp {{ session_id }}"},
            {"resume_command": sys.executable},
        ):
            with self.subTest(config=cfg):
                self.assertReply(self.app.call("POST", "/agent-tools", self.acp(config=cfg)), 400, "invalid_request")

    def test_configs_are_stored_in_order_read_back_and_replaced(self):
        settings = {"mode": "auto", "model": "fast", "thinking": True, "budget": 3}
        configs = [
            {"name": "Auto", "session_settings": settings},
            {"name": "Plain", "session_settings": {}},
        ]
        created = self.assertReply(
            self.app.call("POST", "/agent-tools", self.acp(config={"configs": configs})), 201
        ).data

        read = self.app.get(f"/agent-tools/{created['name']}")
        self.assertEqual([item["name"] for item in read["config"]["configs"]], ["Auto", "Plain"])
        self.assertEqual(list(read["config"]["configs"][0]["session_settings"].items()), list(settings.items()))
        self.assertReply(
            self.app.call(
                "PATCH",
                f"/agent-tools/{created['name']}",
                self.acp(name=created["name"], config={"configs": []}),
            ),
            400,
            "invalid_request",
        )
        plain = self.assertReply(self.app.call("POST", "/agent-tools", self.acp()), 201).data
        self.assertEqual(plain["config"]["configs"], [{"name": "Default", "session_settings": {}}])
        self.assertIsNone(plain["config"]["probe_result"])

    def test_the_last_connection_test_is_kept_with_the_agent(self):
        result = {"ok": True, "result": {"modes": []}, "message": None, "tested_at": "2026-11-30T00:00:00Z"}
        created = self.assertReply(
            self.app.call("POST", "/agent-tools", self.acp(config={"probe_result": result})), 201
        ).data

        self.assertEqual(self.app.get(f"/agent-tools/{created['name']}")["config"]["probe_result"], result)
        for value in ("text", ["a"]):
            with self.subTest(probe_result=value):
                reply = self.app.call("POST", "/agent-tools", self.acp(config={"probe_result": value}))
                self.assertReply(reply, 400, "invalid_request")

    def test_bad_configs_are_reported_under_configs_with_the_other_problems(self):
        bad = (
            [{"name": " ", "session_settings": {}}],
            [{"name": "A", "session_settings": {}}, {"name": "A", "session_settings": {}}],
            [{"name": "A", "session_settings": {"": "x"}}],
            [{"name": "A", "session_settings": {"a\nb": "x"}}],
        )
        for configs in bad:
            with self.subTest(configs=configs):
                reply = self.app.call("POST", "/agent-tools", self.acp(display_name=" ", config={"configs": configs}))

                self.assertReply(reply, 400, "invalid_request")
                names = [field["name"] for field in reply.data["error"]["fields"]]
                self.assertCountEqual(names, ["display_name", "config.configs"])

        for settings in ({"mode": None}, {"mode": ["a"]}, {"mode": {"a": 1}}):
            with self.subTest(settings=settings):
                reply = self.app.call(
                    "POST", "/agent-tools", self.acp(config={"configs": [{"name": "A", "session_settings": settings}]})
                )

                self.assertReply(reply, 400, "invalid_request")

    def test_a_command_agent_has_no_configs_and_no_probe_result(self):
        for extra in (
            {"configs": [{"name": "A", "session_settings": {"mode": "auto"}}]},
            {"probe_result": {"ok": True}},
        ):
            with self.subTest(extra=extra):
                reply = self.app.call("POST", "/agent-tools", self.body(self.unique("agent"), config=extra))

                self.assertReply(reply, 400, "invalid_request")

    def test_an_unknown_agent_type_is_refused(self):
        self.assertReply(self.app.call("POST", "/agent-tools", self.acp(type="opencode")), 400, "invalid_request")


class DeletingAnAgentTests(DefinitionCase):
    kind = "agent-tools"

    def test_an_agent_that_is_a_chat_selection_is_kept_there_and_the_chat_reports_a_configuration_error(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": identifier})

        self.assertReply(self.app.call("DELETE", f"/agent-tools/{identifier}"), 204)

        # the Chat selection stays; it now reads as a missing reference instead of silently naming another Agent
        chat_agent = self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["agent_tool"]
        self.assertEqual(chat_agent, {"name": identifier, "display_name": None, "status": "missing"})
        sent = self.app.call(
            "POST", f"/workspaces/{workspace}/chats/{chat['number']}/messages", {"role": "user", "content": "hello"}
        )
        self.assertEqual(sent.status, 503, sent.data)  # an execution precondition is not met
        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}/messages")["items"], []
        )  # nothing stored

    def test_deleting_an_agent_clears_it_from_the_presets_that_named_it(self):
        identifier = self.unique("agent")
        self.app.post("/agent-tools", self.body(identifier))
        preset = self.app.post("/agent-presets", {"name": f"preset-{identifier}", "agent_tool_name": identifier})

        self.assertReply(self.app.call("DELETE", f"/agent-tools/{identifier}"), 204)

        after = self.app.get(f"/agent-presets/{preset['id']}")
        self.assertIsNone(after["agent_tool"])


class WorkflowTests(DefinitionCase):
    kind = "workflows"
    preview_kind = "workflow"

    def setUp(self):
        super().setUp()
        self.workspace_name = self.make_workspace("wf", standard_workflows=False)
        self.base = f"/workspaces/{self.workspace_name}/workflows"

    def preview_path(self) -> str:
        return f"{self.base}/preview"

    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        identifier = self.unique("flow")
        body = self.body(
            identifier,
            display_name=" ",
            config={"command": "/no/such/program", "options": '"unclosed', "timeout_sec": 0},
        )

        reply = self.assertReply(self.app.call("POST", self.base, body), 400, "invalid_request")

        self.assertCountEqual(
            self.field_names(reply), ["display_name", "config.command", "config.options", "config.timeout_sec"]
        )
        self.assertReply(self.app.call("GET", f"{self.base}/{identifier}"), 404, "not_found")

    def test_a_duplicate_identifier_is_a_conflict_alone_and_a_bad_request_with_other_problems(self):
        taken = self.unique("flow")
        self.app.post(self.base, self.body(taken))

        alone = self.assertReply(self.app.call("POST", self.base, self.body(taken)), 409, "conflict")
        mixed = self.assertReply(
            self.app.call("POST", self.base, self.body(taken, display_name="")), 400, "invalid_request"
        )

        self.assertEqual(self.field_names(alone), ["name"])
        self.assertCountEqual(self.field_names(mixed), ["name", "display_name"])

    def test_a_replacement_reports_every_problem_and_changes_nothing(self):
        identifier = self.unique("flow")
        self.app.post(self.base, self.body(identifier))

        reply = self.assertReply(
            self.app.call(
                "PATCH",
                f"{self.base}/{identifier}",
                self.body(identifier, display_name="", config={"command": "/no/such/x"}),
            ),
            400,
            "invalid_request",
        )

        self.assertEqual(self.field_names(reply), ["display_name", "config.command"])
        self.assertEqual(self.app.get(f"{self.base}/{identifier}")["display_name"], identifier.upper())

    def test_a_workflow_is_registered_read_replaced_and_deleted(self):
        identifier = self.unique("workflow")

        created = self.assertReply(
            self.app.call("POST", self.base, self.body(identifier, config={"timeout_sec": 30})), 201
        ).data
        self.assertEqual((created["name"], created["config"]["timeout_sec"]), (identifier, 30))
        self.assertNotIn("id", created)
        self.assertEqual(created["version"], 1)
        self.assertIn(identifier, [w["name"] for w in self.app.get(self.base)["items"]])

        replaced = self.assertReply(
            self.app.call("PATCH", f"{self.base}/{identifier}", self.body(identifier, config={})), 200
        ).data
        self.assertEqual(replaced["config"]["timeout_sec"], 3600)

        self.assertReply(self.app.call("DELETE", f"{self.base}/{identifier}"), 204)
        self.assertReply(self.app.call("GET", f"{self.base}/{identifier}"), 404, "not_found")

    def test_the_identifier_is_fixed_and_cannot_repeat(self):
        identifier = self.unique("workflow")
        self.app.post(self.base, self.body(identifier))

        self.assertReply(self.app.call("POST", self.base, self.body(identifier)), 409, "conflict")
        self.assertReply(
            self.app.call("PATCH", f"{self.base}/{identifier}", self.body(self.unique("other"))), 400, "invalid_request"
        )

    def test_the_timeout_must_be_a_positive_whole_number_and_defaults_to_3600(self):
        defaulted = self.assertReply(self.app.call("POST", self.base, self.body(self.unique("workflow"))), 201).data
        self.assertEqual(defaulted["config"]["timeout_sec"], 3600)
        for timeout in (None, 0, -5, 1.5):
            with self.subTest(timeout=timeout):
                body = self.body(self.unique("workflow"), config={"timeout_sec": timeout})
                self.assertReply(self.app.call("POST", self.base, body), 400, "invalid_request")

    def test_options_follow_the_same_text_rules_and_may_use_the_work_directory_only(self):
        self.assertEqual(self.arguments("--dir '{{ work_directory }}' 'a b'")[0], "--dir")
        self.assertEqual(len(self.arguments("--dir '{{ work_directory }}' 'a b'")), 3)
        for options in ("'unclosed", "{{ prompt }}", "{{ session_id }}", "{{ nope }}"):
            with self.subTest(options=options):
                body = self.body(self.unique("workflow"), config={"options": options})
                self.assertReply(self.app.call("POST", self.base, body), 400, "invalid_request")
                self.assertFalse(self.preview(options)["ok"])

    def test_a_missing_command_is_refused(self):
        body = self.body(self.unique("workflow"), config={"command": "/no/such/command"})

        self.assertReply(self.app.call("POST", self.base, body), 400, "invalid_request")

    def test_an_unknown_workflow_is_404(self):
        self.assertReply(self.app.call("GET", f"{self.base}/ghost"), 404, "not_found")
        self.assertReply(self.app.call("PATCH", f"{self.base}/ghost", self.body("ghost")), 404, "not_found")
        self.assertReply(self.app.call("DELETE", f"{self.base}/ghost"), 404, "not_found")

    def test_the_same_name_can_be_used_in_two_workspaces_and_each_keeps_its_own(self):
        other = self.make_workspace("wf", standard_workflows=False)
        identifier = self.unique("shared")

        self.app.post(self.base, self.body(identifier, display_name="First"))
        self.app.post(f"/workspaces/{other}/workflows", self.body(identifier, display_name="Second"))

        self.assertEqual(self.app.get(f"{self.base}/{identifier}")["display_name"], "First")
        self.assertEqual(self.app.get(f"/workspaces/{other}/workflows/{identifier}")["display_name"], "Second")
        self.assertEqual(self.app.get(f"{self.base}/{identifier}")["workspace_name"], self.workspace_name)
        self.assertReply(self.app.call("DELETE", f"{self.base}/{identifier}"), 204)
        self.assertEqual(self.app.get(f"/workspaces/{other}/workflows/{identifier}")["display_name"], "Second")

    def test_a_workflow_of_another_workspace_is_unknown_and_cannot_be_bound_to_a_queue_or_job(self):
        other = self.make_workspace("wf", standard_workflows=False)
        identifier = self.unique("elsewhere")
        self.app.post(f"/workspaces/{other}/workflows", self.body(identifier))
        task = self.app.post(f"/workspaces/{self.workspace_name}/tasks", {"title": "t", "content": "c"})

        self.assertReply(self.app.call("GET", f"{self.base}/{identifier}"), 404, "not_found")
        self.assertNotIn(identifier, [w["name"] for w in self.app.get(self.base)["items"]])
        queue = self.assertReply(
            self.app.call("PATCH", f"/workspaces/{self.workspace_name}/queues/1", {"workflow_name": identifier}),
            400,
            "invalid_request",
        )
        self.assertEqual(queue.data["error"]["fields"][0]["name"], "workflow_name")
        job = {"task_number": task["number"], "queue_number": 1, "workflow_name": identifier}
        self.assertReply(self.app.call("POST", f"/workspaces/{self.workspace_name}/jobs", job), 400, "invalid_request")
        self.assertReply(
            self.app.call("PATCH", f"/workspaces/{other}/queues/1", {"workflow_name": identifier}), 200
        )  # its own Workspace can use it

    def test_an_unknown_workspace_is_404(self):
        self.assertReply(self.app.call("GET", "/workspaces/ghost-ws/workflows"), 404, "not_found")
        self.assertReply(
            self.app.call("POST", "/workspaces/ghost-ws/workflows", self.body(self.unique("workflow"))),
            404,
            "not_found",
        )

    def test_reading_needs_viewer_and_changing_needs_user_and_only_user_sees_the_command(self):
        identifier = self.unique("workflow")
        self.app.post(self.base, self.body(identifier))
        viewer = self.app.make_token(self.unique("viewer"), "viewer", [self.workspace_name])
        user = self.app.make_token(self.unique("user"), "user", [self.workspace_name])
        outsider = self.app.make_token(self.unique("outsider"), "user", [self.make_workspace("wf")])

        seen = self.assertReply(self.app.call("GET", f"{self.base}/{identifier}", token=viewer), 200).data
        whole = self.assertReply(self.app.call("GET", f"{self.base}/{identifier}", token=user), 200).data
        self.assertNotIn("config", seen)
        self.assertIn("config", whole)
        self.assertReply(
            self.app.call("GET", self.base, token=outsider), 404, "not_found"
        )  # another Workspace is not shown
        self.assertReply(self.app.call("POST", self.base, self.body(self.unique("w")), token=viewer), 403, "forbidden")
        self.assertReply(
            self.app.call("PATCH", f"{self.base}/{identifier}", self.body(identifier), token=viewer),
            403,
            "forbidden",
        )
        self.assertReply(self.app.call("DELETE", f"{self.base}/{identifier}", token=viewer), 403, "forbidden")
        created = self.app.call("POST", self.base, self.body(self.unique("made")), token=user)
        self.assertReply(created, 201)
