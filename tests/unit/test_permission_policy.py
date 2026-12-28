import json
import os
import tempfile
import unittest
from pathlib import Path, PurePosixPath

import pytest

from towaflow.infra.permission_policy import (
    default_permission_rules,
    extract_permission_rule,
    permission_tool_label,
)

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_workspace]


def call(kind, *paths, name=None, title="t", raw_input=None):
    tool = {"toolCallId": "c1", "kind": kind, "title": title}
    if name:
        tool["name"] = name
    if paths:
        tool["locations"] = [{"path": p} for p in paths]
    if raw_input is not None:
        tool["rawInput"] = raw_input
    return tool


class DefaultRuleTests(unittest.TestCase):
    def test_a_new_workspace_starts_with_the_eight_tools_of_towaflow(self):
        rules = default_permission_rules()
        self.assertEqual(
            [rule.tool_name for rule in rules],
            [
                "towaflow:task_list",
                "towaflow:task_get",
                "towaflow:task_create",
                "towaflow:task_update",
                "towaflow:knowledge_list",
                "towaflow:knowledge_get",
                "towaflow:knowledge_create",
                "towaflow:knowledge_update",
            ],
        )
        self.assertTrue(all(rule.kind == "mcp" and rule.match_target == "" and rule.label for rule in rules))


class BuiltInToolTests(unittest.TestCase):
    def test_every_spelling_of_a_tool_of_towaflow_is_one_rule(self):
        for name in (
            "mcp_towaflow_task_list",
            "mcp__towaflow__task_list",
            "towaflow/task_list",
        ):
            for kind in ("other", "execute", None):
                rule = extract_permission_rule(call(kind, name=name, raw_input={"title": "x"}), cwd=None)
                self.assertEqual(
                    (rule.kind, rule.tool_name, rule.match_target),
                    ("mcp", "towaflow:task_list", ""),
                    (name, kind),
                )

    def test_call_mcp_tool_meta_wrapper_extracts_builtin_and_other_mcp_tools(self):
        builtin = call(
            "execute",
            name="call_mcp_tool",
            title="MCP Tool task_create",
            raw_input={"ServerName": "towaflow", "ToolName": "task_create", "Arguments": {"title": "t"}},
        )
        rule = extract_permission_rule(builtin, cwd=None)
        self.assertEqual(
            (rule.kind, rule.tool_name, rule.match_target, rule.label),
            ("mcp", "towaflow:task_create", "", "Create a Task"),
        )
        self.assertEqual(permission_tool_label(builtin), "towaflow/task_create")

        other = call(
            "execute",
            name="call_mcp_tool",
            title="MCP Tool create_issue",
            raw_input={"ServerName": "github", "ToolName": "create_issue", "Arguments": {"title": "bug"}},
        )
        other_rule = extract_permission_rule(other, cwd=None)
        self.assertEqual(
            (other_rule.kind, other_rule.tool_name, other_rule.match_target, other_rule.label),
            ("mcp", "github:create_issue", "", "github/create_issue"),
        )
        self.assertEqual(permission_tool_label(other), "github/create_issue")

        direct = call("execute", name="mcp__github__create_issue", raw_input={"title": "bug"})
        direct_rule = extract_permission_rule(direct, cwd=None)
        self.assertEqual(
            (direct_rule.kind, direct_rule.tool_name, direct_rule.match_target, direct_rule.label),
            ("mcp", "github:create_issue", "", "github/create_issue"),
        )
        self.assertEqual(permission_tool_label(direct), "mcp__github__create_issue")

    def test_malformed_or_spoofed_call_mcp_tool_has_no_rule(self):
        for bad in (
            call("other", name="call_mcp_tool"),
            call("execute", name="call_mcp_tool", raw_input={"ServerName": "towaflow"}),
            call("execute", name="call_mcp_tool", raw_input={"ServerName": "", "ToolName": "task_create"}),
            call("execute", name="call_mcp_tool", raw_input={"ServerName": "a:b", "ToolName": "tool"}),
            call("execute", name="call_mcp_tool", raw_input={"ServerName": "a\nb", "ToolName": "tool"}),
            call(
                "execute",
                name="call_mcp_tool",
                raw_input={"ServerName": "towaflow", "ToolName": "task_create", "command": "rm -rf /"},
            ),
            call(
                "edit",
                name="call_mcp_tool",
                raw_input={"ServerName": "towaflow", "ToolName": "task_create"},
            ),
            call(
                "execute",
                "a.py",
                name="call_mcp_tool",
                raw_input={"ServerName": "towaflow", "ToolName": "task_create"},
            ),
            call(
                "execute",
                name="call_mcp_tool",
                raw_input={"ServerName": "s" * 100, "ToolName": "t" * 150},
            ),
        ):
            self.assertIsNone(extract_permission_rule(bad, cwd=None), bad)

    def test_a_command_or_an_edit_that_borrows_the_name_is_not_a_tool_of_towaflow(self):
        for kind in ("execute", "edit", "delete", "move"):
            self.assertIsNone(
                extract_permission_rule(
                    call(kind, name="mcp_towaflow_task_create", raw_input={"command": "x"}), cwd=None
                ),
                kind,
            )
        self.assertIsNone(extract_permission_rule(call("other", "src/a.py", name="mcp_towaflow_task_create"), cwd=None))

    def test_a_similar_name_is_another_tool(self):
        rule = extract_permission_rule(call("other", name="mcp_towaflow_task_list_x"), cwd=None)
        self.assertEqual((rule.kind, rule.tool_name), ("other", "mcp_towaflow_task_list_x"))
        self.assertIsNone(extract_permission_rule(call("other", title="mcp_towaflow_task_create"), cwd=None))


class CommandRuleTests(unittest.TestCase):
    def test_a_command_is_matched_by_its_exact_text(self):
        rule = extract_permission_rule(call("execute", raw_input={"command": "  ls -la  "}), cwd=None)
        self.assertEqual((rule.kind, rule.tool_name, rule.match_target), ("execute", "execute", "ls -la"))
        self.assertEqual(rule.label, "Run command: ls -la")

    def test_the_command_comes_from_structured_raw_input_only(self):
        for raw_input in ({"CommandLine": "pwd"}, {"cmd": "pwd"}):
            rule = extract_permission_rule(call("execute", title="pwd", raw_input=raw_input), cwd=None)
            self.assertEqual(rule.match_target, "pwd", raw_input)
        self.assertIsNone(extract_permission_rule(call("execute", title="pwd", raw_input=None), cwd=None))

    def test_a_vague_command_has_no_rule(self):
        for tool in (
            call("execute", title="   "),
            call("execute", raw_input={"command": ""}, title=""),
            call("execute", raw_input={"command": "a\0b"}),
            call("execute", raw_input={"command": "x" * 1001}),
            {"kind": "execute"},
        ):
            self.assertIsNone(extract_permission_rule(tool, cwd=None), tool)


class FileRuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.cwd = base / "work"
        self.outside = base / "outside"
        for folder in (self.cwd / "src", self.cwd / ".git", self.outside):
            folder.mkdir(parents=True)

    def rule(self, kind, *paths):
        return extract_permission_rule(call(kind, *paths), cwd=self.cwd)

    def test_the_paths_are_relative_sorted_and_without_duplicates(self):
        rule = self.rule("edit", str(self.cwd / "src" / "b.py"), "src/a.py", "src/a.py")
        self.assertEqual((rule.kind, rule.tool_name), ("edit", "edit"))
        self.assertEqual(json.loads(rule.match_target), ["src/a.py", "src/b.py"])
        self.assertEqual(rule.label, "Edit: src/a.py, src/b.py")

    def test_a_read_outside_is_named_by_its_resolved_path(self):
        rule = self.rule("read", str(self.outside / "notes.txt"))
        self.assertEqual(json.loads(rule.match_target), [str(self.outside / "notes.txt")])

    def test_a_change_outside_the_directory_has_no_rule(self):
        for kind in ("edit", "delete", "move"):
            self.assertIsNone(self.rule(kind, str(self.outside / "x")), kind)
            self.assertIsNone(self.rule(kind, "src/a.py", "../outside/x"), kind)

    def test_a_change_in_git_or_towaflow_has_no_rule_in_any_case(self):
        for path in (".git/config", ".GIT/config", ".towaflow/x", "src/.Towaflow/y", "./.git"):
            for kind in ("edit", "delete", "move"):
                self.assertIsNone(self.rule(kind, path), (kind, path))
        self.assertIsNotNone(self.rule("read", ".git/config"))  # a read changes nothing

    def test_a_link_out_of_the_directory_or_to_git_has_no_rule_for_a_change(self):
        os.symlink(self.outside, self.cwd / "escape")
        os.symlink(self.cwd / ".git", self.cwd / "g")
        self.assertIsNone(self.rule("edit", "escape/x"))
        self.assertIsNone(self.rule("edit", "g/config"))

    def test_a_call_without_a_clear_path_has_no_rule(self):
        self.assertIsNone(self.rule("edit"))
        self.assertIsNone(extract_permission_rule(call("edit", "a"), cwd=None))
        self.assertIsNone(self.rule("edit", ""))
        self.assertIsNone(self.rule("edit", "a\0b"))
        self.assertIsNone(self.rule("search", *[f"f{i}" for i in range(51)]))
        self.assertIsNone(extract_permission_rule({"kind": "edit", "locations": "src"}, cwd=self.cwd))

    def test_container_mode_normalizes_posix_paths_without_host_fs_and_blocks_protected_or_escaping_paths(self):
        # Use container working directories that do not need to exist on the host filesystem.
        for container_cwd in (PurePosixPath("/home/towaflow"), PurePosixPath("/workspace")):
            r1 = extract_permission_rule(
                call("edit", f"{container_cwd}/src/app.py"), cwd=container_cwd, container_mode=True
            )
            r2 = extract_permission_rule(call("edit", "src/app.py"), cwd=container_cwd, container_mode=True)
            r3 = extract_permission_rule(
                call("edit", f"{container_cwd}/src/../src/app.py"), cwd=container_cwd, container_mode=True
            )
            self.assertIsNotNone(r1)
            self.assertIsNotNone(r2)
            self.assertIsNotNone(r3)
            assert r1 is not None and r2 is not None and r3 is not None
            self.assertEqual(r1.match_target, '["src/app.py"]')
            self.assertEqual(r1.key, r2.key)
            self.assertEqual(r1.key, r3.key)

            # Protected directories (.git / .towaflow in any case) and paths outside runtime_cwd are blocked for edits.
            for bad in (
                ".git/config",
                ".GIT/config",
                f"{container_cwd}/.towaflow/state",
                "../etc/passwd",
                f"{container_cwd}/../outside.txt",
                "/etc/hosts",
            ):
                for kind in ("edit", "delete", "move"):
                    self.assertIsNone(
                        extract_permission_rule(call(kind, bad), cwd=container_cwd, container_mode=True),
                        (container_cwd, kind, bad),
                    )

            # Reads outside runtime_cwd or inside .git keep normalized POSIX paths.
            read_outside = extract_permission_rule(call("read", "/etc/hosts"), cwd=container_cwd, container_mode=True)
            self.assertIsNotNone(read_outside)
            assert read_outside is not None
            self.assertEqual(read_outside.match_target, '["/etc/hosts"]')
            read_git = extract_permission_rule(call("read", ".git/config"), cwd=container_cwd, container_mode=True)
            self.assertIsNotNone(read_git)
            assert read_git is not None
            self.assertEqual(read_git.match_target, '[".git/config"]')

        # Non-absolute container cwd fails closed.
        self.assertIsNone(extract_permission_rule(call("edit", "src/app.py"), cwd="relative/dir", container_mode=True))


class OtherToolTests(unittest.TestCase):
    def test_another_tool_is_matched_by_its_name(self):
        rule = extract_permission_rule(call("fetch", name="  web_fetch  "), cwd=None)
        self.assertEqual((rule.kind, rule.tool_name, rule.match_target), ("fetch", "web_fetch", ""))
        self.assertEqual(extract_permission_rule(call(None, name="x"), cwd=None).kind, "other")

    def test_a_call_that_is_not_an_object_or_has_no_name_has_no_rule(self):
        for tool in (None, "edit", [], {}, {"kind": "fetch"}, call("fetch")):
            self.assertIsNone(extract_permission_rule(tool, cwd=None), tool)
