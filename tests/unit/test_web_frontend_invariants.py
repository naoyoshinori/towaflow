"""Static architectural boundary, OpenAPI contract, and wiring checks for the Web frontend.

Behavioral invariants for pure frontend modules (`core/async.js`, `core/api.js`,
`core/router.js`, `shell/notifications-logic.js`, `screens/chat/chat-drafts.js`)
live in `tests/js/*.test.mjs`. This module enforces structural constraints that
span multiple ES modules or cannot be checked cleanly at runtime.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import pytest

from tests.support.oracles.js_inspector import parse_js_module, unquote_js_string

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]

WEB_ROOT = Path("src/towaflow/web")
WEB_JS = WEB_ROOT / "js"


class FrontendModuleBoundaryTests(unittest.TestCase):
    def test_no_es_module_import_cycles(self) -> None:
        root = WEB_ROOT.resolve()
        js_files = [root / "app.js"] + sorted((root / "js").rglob("*.js"))
        edges: dict[str, set[str]] = {}
        for f in js_files:
            rel = str(f.relative_to(root))
            edges[rel] = set()
            for spec in parse_js_module(f).static_imports():
                if spec.startswith("."):
                    target = (f.parent / spec).resolve()
                    edges[rel].add(str(target.relative_to(root)))

        visited: set[str] = set()
        in_stack: set[str] = set()
        stack: list[str] = []
        cycles: list[list[str]] = []

        def dfs(node: str) -> None:
            visited.add(node)
            in_stack.add(node)
            stack.append(node)
            for nxt in sorted(edges.get(node, ())):
                if nxt not in visited:
                    dfs(nxt)
                elif nxt in in_stack:
                    idx = stack.index(nxt)
                    cycles.append(stack[idx:] + [nxt])
            stack.pop()
            in_stack.remove(node)

        for node in sorted(edges):
            if node not in visited:
                dfs(node)

        self.assertEqual(cycles, [], f"Unexpected ES module import cycles: {cycles}")

    def test_strict_four_layer_import_direction(self) -> None:
        layer_order = {"core": 0, "ui": 1, "shell": 2, "screens": 3}
        root = WEB_JS.resolve()
        violations: list[str] = []
        for path in sorted(root.rglob("*.js")):
            src_parts = path.relative_to(root).parts
            src_layer = src_parts[0]
            if src_layer not in layer_order:
                continue
            for spec in parse_js_module(path).static_imports():
                if not spec.startswith("."):
                    continue
                target = (path.parent / spec).resolve()
                if not target.is_relative_to(root):
                    continue
                tgt_layer = target.relative_to(root).parts[0]
                if tgt_layer in layer_order and layer_order[tgt_layer] > layer_order[src_layer]:
                    violations.append(
                        f"{path.relative_to(root)} ({src_layer}) -> {target.relative_to(root)} ({tgt_layer})"
                    )
        self.assertEqual(violations, [], f"Upward layer import violations: {violations}")

    def test_layer_boundaries_and_encapsulated_stoppers(self) -> None:
        api = parse_js_module(WEB_JS / "core" / "api.js")
        self.assertEqual(api.static_imports(), [], "core/api.js must not import other modules")
        self.assertNotIn("stoppers", {name for _, name in api.exported_bindings()})
        self.assertIn(("function", "registerStopper"), api.exported_bindings())

        for shell_file in sorted((WEB_JS / "shell").glob("*.js")):
            mod = parse_js_module(shell_file)
            for target in mod.static_imports():
                self.assertNotIn(
                    "/screens/",
                    target,
                    f"shell module {shell_file.name} must not import screens/: {target}",
                )
            for arg_tokens in mod.dynamic_imports():
                for tok in arg_tokens:
                    if tok.kind == "string":
                        self.assertNotIn(
                            "/screens/",
                            unquote_js_string(tok.value),
                            f"shell module {shell_file.name} must not dynamically import screens/",
                        )

        task_menu = parse_js_module(WEB_JS / "screens" / "tasks" / "task-menu.js")
        self.assertFalse(
            any("task-modal.js" in spec for spec in task_menu.static_imports()),
            "task-menu.js must not import task-modal.js",
        )
        for arg_tokens in task_menu.dynamic_imports():
            for tok in arg_tokens:
                if tok.kind == "string":
                    self.assertNotIn("task-modal.js", unquote_js_string(tok.value))

    def test_no_manual_current_workspace_api_paths_outside_state_logic(self) -> None:
        for path in sorted(WEB_JS.rglob("*.js")):
            if path.name == "state-logic.js":
                continue
            mod = parse_js_module(path)
            self.assertFalse(
                mod.has_template_interpolation("/workspaces/", "encodeURIComponent(currentWorkspace)"),
                f"Use workspacePath/listPath/inWorkspace instead of manual path in {path}",
            )

    def test_no_raw_global_overlay_popup_or_crumb_queries_outside_dom(self) -> None:
        forbidden_selectors = {
            ".overlay",
            ".menu.popup",
            ".overlay, .menu.popup",
            ".menu.popup, .overlay",
            ".crumb input",
        }
        for path in sorted(WEB_JS.rglob("*.js")):
            if path.name == "dom.js":
                continue
            mod = parse_js_module(path)
            for args in mod.call_arguments("document.querySelector"):
                if len(args) == 1 and len(args[0]) == 1 and args[0][0].kind == "string":
                    selector = unquote_js_string(args[0][0].value)
                    self.assertNotIn(
                        selector,
                        forbidden_selectors,
                        f"Use ui/dom.js state helper instead of document.querySelector({selector!r}) in {path}",
                    )

    def test_no_direct_location_hash_or_replace_outside_router(self) -> None:
        files = [WEB_ROOT / "app.js"] + sorted(WEB_JS.rglob("*.js"))
        for path in files:
            if path.name == "router.js":
                continue
            mod = parse_js_module(path)
            self.assertFalse(
                mod.has_member_access("location", "hash"),
                f"Use core/router.js instead of location.hash in {path}",
            )
            self.assertFalse(
                mod.has_call("location.replace"),
                f"Use core/router.js instead of location.replace in {path}",
            )

    def test_task_modal_and_detail_panel_share_task_editor(self) -> None:
        for rel in (
            "screens/tasks/task-modal.js",
            "screens/tasks/task-detail-panel.js",
        ):
            mod = parse_js_module(WEB_JS / rel)
            self.assertIn("./task-editor.js", mod.static_imports(), f"{rel} should delegate to task-editor.js")
            self.assertFalse(mod.has_call("createEditorHistory"), f"{rel} must not duplicate history setup")
            self.assertFalse(mod.has_call("createEditorFooter"), f"{rel} must not duplicate footer setup")

    def test_chat_views_share_chat_controls(self) -> None:
        chat = parse_js_module(WEB_JS / "screens" / "chat" / "chat.js")
        self.assertIn("./chat-controls.js", chat.static_imports())
        self.assertTrue(chat.function_body("newChatView").has_call("createChatAgentControls"))
        self.assertTrue(chat.function_body("chatView", exported=True).has_call("createChatAgentControls"))

    def test_app_js_dynamically_imports_screens(self) -> None:
        app = parse_js_module(WEB_ROOT / "app.js")
        screen_static = [target for target in app.static_imports() if "/screens/" in target]
        self.assertEqual(
            sorted(screen_static),
            ["./js/screens/settings/settings-screen.js", "./js/screens/sign-in.js"],
            f"app.js should only statically import sign-in.js and settings-screen.js from screens/: {screen_static}",
        )
        self.assertTrue(app.has_dynamic_import())
        self.assertTrue(app.has_identifier("routeSeq"))

    def test_high_frequency_views_avoid_json_stringify_fingerprints(self) -> None:
        for rel in (
            "screens/tasks/tasks.js",
            "screens/queue/queue.js",
            "screens/queue/history.js",
        ):
            mod = parse_js_module(WEB_JS / rel)
            self.assertFalse(
                mod.has_call("JSON.stringify"),
                f"Use lightweight fingerprint helper instead of JSON.stringify in {rel}",
            )


class FrontendOpenApiContractTests(unittest.TestCase):
    def test_no_stale_agent_tool_config_name_references(self) -> None:
        for path in sorted(WEB_JS.rglob("*.js")):
            mod = parse_js_module(path)
            self.assertFalse(
                mod.has_identifier("agent_tool_config_name")
                or mod.has_string_containing("agent_tool_config_name")
                or mod.has_template_containing("agent_tool_config_name")
                or mod.has_comment_containing("agent_tool_config_name"),
                f"Stale API field name in {path}",
            )

    def test_all_openapi_jsdoc_type_imports_resolve_and_exist(self) -> None:
        dts_path = Path("docs/generated/api-v1.d.ts").resolve()
        dts_src = dts_path.read_text(encoding="utf-8")
        exported = set(re.findall(r"^export (?:interface|type) ([A-Za-z0-9_]+)", dts_src, re.M))

        checked = 0
        for path in sorted(WEB_JS.rglob("*.js")):
            mod = parse_js_module(path)
            for rel_target, type_name in mod.jsdoc_type_imports("api-v1.d.ts"):
                resolved = (path.parent / rel_target).resolve()
                self.assertEqual(
                    resolved,
                    dts_path,
                    f"Broken api-v1.d.ts relative path in {path}: {rel_target}",
                )
                self.assertIn(
                    type_name,
                    exported,
                    f"Unknown OpenAPI type {type_name} referenced in {path}",
                )
                checked += 1
        self.assertGreaterEqual(checked, 20, "Expected OpenAPI JSDoc type references across core/screens")

    def test_api_client_layer_boundaries_and_adoption(self) -> None:
        client = parse_js_module(WEB_JS / "core" / "api-client.js")
        self.assertEqual(
            sorted(client.static_imports()),
            ["./api.js", "./state-logic.js"],
            "core/api-client.js must only depend on core/api.js and core/state-logic.js",
        )
        for rel in (
            "screens/tasks/task-editor.js",
            "screens/chat/chat.js",
            "screens/knowledge/knowledge-modal.js",
            "core/presets.js",
            "screens/settings/settings-definitions.js",
        ):
            mod = parse_js_module(WEB_JS / rel)
            self.assertTrue(
                any(target.endswith(("core/api-client.js", "./api-client.js")) for target in mod.static_imports()),
                f"{rel} should adopt typed core/api-client.js helpers",
            )


class FrontendLifecycleAndGuardTests(unittest.TestCase):
    def test_presets_not_fetched_at_module_top_level_and_cleared_on_session_reset(self) -> None:
        km = parse_js_module(WEB_JS / "screens" / "knowledge" / "knowledge-modal.js")
        self.assertFalse(
            km.has_top_level_call("refreshKnowledgePresets"),
            "knowledge-modal.js must not trigger GET /agent-presets on module load",
        )
        self.assertTrue(km.has_call("onSessionClear"))

        presets = parse_js_module(WEB_JS / "core" / "presets.js")
        self.assertTrue(presets.has_call("onSessionClear"))
        self.assertTrue(presets.has_identifier("invalidatePresetsCache"))

        state = parse_js_module(WEB_JS / "core" / "state.js")
        self.assertIn(("function", "onSessionClear"), state.exported_bindings())

    def test_chat_submit_uses_single_flight_and_shared_mount_conversation(self) -> None:
        chat = parse_js_module(WEB_JS / "screens" / "chat" / "chat.js")
        mount_body = chat.function_body("mountConversation", exported=True)
        self.assertTrue(mount_body.has_call("createSingleFlight"))

        chat_view_body = chat.function_body("chatView", exported=True)
        job_detail = parse_js_module(WEB_JS / "screens" / "queue" / "job-detail.js")
        self.assertTrue(chat_view_body.has_call("mountConversation"))
        self.assertTrue(job_detail.has_call("mountConversation"))

        composer = parse_js_module(WEB_JS / "screens" / "chat" / "chat-composer.js")
        self.assertFalse(composer.has_identifier("jobChatComposer"))

    def test_async_loaders_use_generation_guards(self) -> None:
        shell_mod = parse_js_module(WEB_JS / "shell" / "shell.js")
        self.assertTrue(shell_mod.has_call("createLatestGuard"))

        queue_mod = parse_js_module(WEB_JS / "screens" / "queue" / "queue.js")
        self.assertTrue(queue_mod.has_call("createLatestGuard"))

    def test_screen_lifecycle_registers_stoppers(self) -> None:
        feed = parse_js_module(WEB_JS / "screens" / "chat" / "conversation-feed.js")
        self.assertTrue(feed.has_call("registerStopper"))

        defs = parse_js_module(WEB_JS / "screens" / "settings" / "settings-definitions.js")
        self.assertTrue(defs.has_call("registerStopper"))

    def test_settings_screens_do_not_duplicate_initial_load_with_watch_now(self) -> None:
        for rel in (
            "screens/settings/settings-system.js",
            "screens/settings/settings-workspace.js",
        ):
            mod = parse_js_module(WEB_JS / rel)
            self.assertFalse(mod.has_call("host.watchNow"), f"Duplicate initial load via host.watchNow in {rel}")

    def test_shell_delegates_open_chat_number_and_notifications_passes_workspace(self) -> None:
        shell_mod = parse_js_module(WEB_JS / "shell" / "shell.js")
        self.assertTrue(shell_mod.function_body("openChatNumber", exported=True).has_call("chatNumberFromHash"))

        notif = parse_js_module(WEB_JS / "shell" / "notifications.js")
        self.assertTrue(notif.has_identifier("currentWorkspace"))
