"""Browser scenarios for Settings -> Container Profiles and Workspace Execution Mode / Agent probe."""

from __future__ import annotations

import json

import pytest

from tests.support.agents import add_acp_agent
from tests.support.browser import BrowserCase

pytestmark = [pytest.mark.domain_catalog, pytest.mark.domain_workspace]


class ContainerProfilesUiTests(BrowserCase):
    background_automation = False

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})

    def test_container_profile_crud_and_probe_flow(self) -> None:
        page = self.open("#/settings/container-profiles")
        page.get_by_text("TowaFlow Antigravity", exact=True).wait_for()
        page.get_by_text("Configure Docker container environments for running Agents.", exact=True).wait_for()
        self.assertEqual(page.get_by_text("null", exact=True).count(), 0)
        self.assertEqual(page.get_by_role("columnheader", name="Service", exact=True).count(), 0)

        page.get_by_role("button", name="New", exact=True).click()
        form = page.get_by_test_id("container-profile-form")
        form.wait_for(state="visible")

        form.get_by_test_id("container-profile-display-name").fill("Node Dev")
        form.get_by_test_id("container-profile-name").fill("node-dev")
        form.get_by_test_id("container-profile-service").fill("agent")
        form.get_by_test_id("container-profile-yaml").fill("services:\n  agent:\n    image: your-agent-image:latest\n")

        # Mock profile probe to verify warnings + runner version display without needing Docker image pull.
        def handle_probe(route) -> None:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "message": None,
                        "warnings": ["Service 'agent' publishes fixed host port '8080'."],
                        "result": {"protocol_version": 1, "runner_version": "0.1.0"},
                    }
                ),
            )

        page.route("**/api/v1/container-profiles/probe", handle_probe)
        form.get_by_test_id("container-profile-probe-button").click()
        form.get_by_test_id("container-profile-probe-status").filter(has_text="0.1.0").wait_for()
        form.get_by_test_id("container-profile-probe-warnings").filter(has_text="8080").wait_for()

        form.get_by_test_id("container-profile-save").click()
        self.app.wait_until(
            lambda: self.app.call("GET", "/container-profiles/node-dev").status == 200,
            "Container Profile to be saved",
        )
        saved = self.app.get("/container-profiles/node-dev")
        self.assertEqual(saved["display_name"], "Node Dev")
        self.assertEqual(saved["service"], "agent")
        self.assertTrue(saved["probe_result"]["ok"])

        # Return to list and delete the created profile.
        page.evaluate("() => { location.hash = '#/settings/container-profiles'; }")
        page.get_by_text("Node Dev").wait_for()
        page.get_by_role("button", name="Delete Node Dev").click()
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
        self.app.wait_until(
            lambda: self.app.call("GET", "/container-profiles/node-dev").status == 404,
            "Container Profile to be deleted",
        )

    def test_workspace_execution_mode_switching_and_agent_probe(self) -> None:
        agent_name = add_acp_agent(self.app, "ws-probe-acp", {})
        self.app.post(
            "/container-profiles",
            {
                "name": "alt-container",
                "display_name": "Alt Container",
                "service": "agent",
                "compose_yaml": "services:\n  agent:\n    image: alpine\n",
            },
        )
        try:
            # Verify Workspaces list shows separate Name column and multi-line Settings rows.
            page = self.open("#/settings/workspaces")
            page.get_by_role("columnheader", name="Name", exact=True).wait_for()
            summary = page.get_by_role("table")
            summary.get_by_text("Execution mode:", exact=True).first.wait_for()
            summary.get_by_text("Container profile:", exact=True).first.wait_for()
            summary.get_by_text("TowaFlow Antigravity", exact=True).first.wait_for()

            # Verify New Workspace defaults to Docker + towaflow-antigravity (display_name only)
            # and exposes Agent Tool (default No Agent Tool) + Connection before saving.
            page.get_by_role("button", name="New", exact=True).click()
            new_form = page.get_by_test_id("workspace-form")
            new_form.wait_for(state="visible")
            new_form.get_by_test_id("ws-execution-section").wait_for(state="visible")
            new_form.get_by_test_id("ws-probe-section").wait_for(state="visible")
            self.assertEqual(new_form.get_by_test_id("ws-execution-mode").get_attribute("data-value"), "docker")
            self.assertEqual(
                new_form.get_by_test_id("ws-container-profile").get_attribute("data-value"),
                "towaflow-antigravity",
            )
            self.assertEqual(
                new_form.get_by_test_id("ws-container-profile").inner_text().strip(), "TowaFlow Antigravity"
            )
            # Container profile is required in Docker mode, so no empty option appears in its menu.
            new_form.get_by_test_id("ws-container-profile").click()
            self.assertEqual(
                page.get_by_role("menu").get_by_role("menuitem", name="No Container Profile", exact=True).count(),
                0,
            )
            page.keyboard.press("Escape")

            new_agent_btn = new_form.get_by_test_id("ws-probe-agent-select")
            new_probe_btn = new_form.get_by_test_id("ws-probe-button")
            self.assertEqual(new_agent_btn.get_attribute("data-value"), "")
            self.assertEqual(new_agent_btn.inner_text().strip(), "No Agent Tool")
            self.assertTrue(new_probe_btn.is_disabled())

            new_probe_bodies: list[dict] = []

            def handle_new_ws_probe(route) -> None:
                new_probe_bodies.append(json.loads(route.request.post_data or "{}"))
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"ok": True, "message": None, "result": {"agentInfo": {"name": "unsaved-agent"}}}),
                )

            page.route("**/api/v1/workspaces/probe-agent", handle_new_ws_probe)
            new_agent_btn.click()
            page.get_by_role("menu").get_by_role("menuitem", name=agent_name, exact=True).click()
            self.assertFalse(new_probe_btn.is_disabled())
            new_probe_btn.click()
            new_form.get_by_test_id("ws-probe-status").filter(has_text="Connected").wait_for()
            self.assertEqual(len(new_probe_bodies), 1)
            self.assertEqual(new_probe_bodies[0]["agent_tool_name"], agent_name)
            self.assertEqual(new_probe_bodies[0]["execution_mode"], "docker")
            self.assertEqual(new_probe_bodies[0]["container_profile_name"], "towaflow-antigravity")

            # Edit default Workspace: switch Execution mode & Container profile via popup menu controls.
            page = self.open("#/settings/workspaces/default")
            form = page.get_by_test_id("workspace-form")
            form.wait_for(state="visible")

            mode_btn = form.get_by_test_id("ws-execution-mode")
            profile_field = form.get_by_test_id("ws-container-profile-field")
            profile_btn = form.get_by_test_id("ws-container-profile")

            self.assertEqual(mode_btn.get_attribute("data-value"), "docker")
            profile_field.wait_for(state="visible")
            self.assertEqual(profile_btn.get_attribute("data-value"), "towaflow-antigravity")

            def pick_menu(button, item_text: str) -> None:
                button.click()
                page.get_by_role("menu").get_by_role("menuitem", name=item_text, exact=True).click()

            # Switch to Host and back to Docker selecting Alt Container.
            pick_menu(mode_btn, "Host")
            self.assertTrue(profile_field.is_hidden())
            pick_menu(mode_btn, "Docker")
            profile_field.wait_for(state="visible")
            pick_menu(profile_btn, "Alt Container")
            self.assertEqual(profile_btn.get_attribute("data-value"), "alt-container")

            # Test connection before saving -> sends unsaved execution_mode & container_profile_name.
            captured_bodies: list[dict] = []

            def handle_ws_probe(route) -> None:
                captured_bodies.append(json.loads(route.request.post_data or "{}"))
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "ok": True,
                            "message": None,
                            "result": {"agentInfo": {"name": "mock-container-agent"}},
                        }
                    ),
                )

            page.route("**/api/v1/workspaces/default/probe-agent", handle_ws_probe)
            pick_menu(form.get_by_test_id("ws-probe-agent-select"), agent_name)
            form.get_by_test_id("ws-probe-button").click()
            form.get_by_test_id("ws-probe-status").filter(has_text="Connected").wait_for()
            self.assertEqual(len(captured_bodies), 1)
            self.assertEqual(captured_bodies[0]["agent_tool_name"], agent_name)
            self.assertEqual(captured_bodies[0]["execution_mode"], "docker")
            self.assertEqual(captured_bodies[0]["container_profile_name"], "alt-container")

            # Save Workspace and verify persisted state.
            save_btn = form.get_by_test_id("ws-save")
            with page.expect_response(
                lambda r: r.request.method == "PATCH" and r.url.endswith("/workspaces/default") and r.status == 200
            ):
                save_btn.click()
            page.get_by_text("Workspace saved").wait_for()
            ws = self.app.get("/workspaces/default")
            self.assertEqual(ws["execution_mode"], "docker")
            self.assertEqual(ws["container_profile_name"], "alt-container")
            self.app.wait_until(lambda: save_btn.is_disabled(), "Save button to settle after save")

            # Restore default profile so subsequent tests keep the initial state.
            pick_menu(profile_btn, "TowaFlow Antigravity")
            self.app.wait_until(lambda: not save_btn.is_disabled(), "Save button to enable after switching profile")
            with page.expect_response(
                lambda r: r.request.method == "PATCH" and r.url.endswith("/workspaces/default") and r.status == 200
            ):
                save_btn.click()
            self.app.wait_until(
                lambda: self.app.get("/workspaces/default")["container_profile_name"] == "towaflow-antigravity",
                "Workspace container_profile_name to revert to towaflow-antigravity",
            )
        finally:
            self.app.call("DELETE", "/container-profiles/alt-container")

    def test_workspace_container_status_destroy_modal_and_edit_confirm(self) -> None:
        # 1. Workspaces list: verify Stopped badge + disabled button, Running+active disabled button,
        #    and Running+idle destroy flow with cancel & confirm modal.
        page = self.open("#/settings/workspaces")
        page.get_by_test_id("ws-container-state").first.wait_for()
        self.assertEqual(page.get_by_test_id("ws-container-state").first.inner_text().strip(), "Stopped")
        self.assertTrue(page.get_by_test_id("ws-destroy-container").first.is_disabled())

        # Stub list response with a running+active workspace first -> button must stay disabled with busy tooltip.
        def stub_workspaces_list(state: str, active: bool):
            def handler(route) -> None:
                if route.request.method != "GET":
                    route.continue_()
                    return
                resp = route.fetch()
                payload = resp.json()
                for item in payload.get("items", []):
                    if item.get("name") == "default":
                        item["container_state"] = state
                        item["container_active"] = active
                route.fulfill(response=resp, body=json.dumps(payload))

            return handler

        busy_handler = stub_workspaces_list("running", True)
        page.route("**/api/v1/workspaces?*", busy_handler)
        page.reload()
        page.get_by_test_id("ws-container-state").filter(has_text="Running").first.wait_for()
        destroy_btn = page.get_by_test_id("ws-destroy-container").first
        self.assertTrue(destroy_btn.is_disabled())
        self.assertIn("running", (destroy_btn.get_attribute("title") or "").lower())
        page.unroute("**/api/v1/workspaces?*", busy_handler)

        # Now stub running + idle -> button enabled, confirmation modal appears, cancel aborts, confirm calls DELETE.
        idle_running_handler = stub_workspaces_list("running", False)
        page.route("**/api/v1/workspaces?*", idle_running_handler)
        destroy_calls: list[str] = []

        def handle_destroy(route) -> None:
            destroy_calls.append(route.request.url)
            route.fulfill(status=204, body="")

        page.route("**/api/v1/workspaces/default/container", handle_destroy)
        page.reload()
        page.get_by_test_id("ws-container-state").filter(has_text="Running").first.wait_for()
        destroy_btn = page.get_by_test_id("ws-destroy-container").first
        self.assertFalse(destroy_btn.is_disabled())

        # Cancel modal -> no DELETE sent.
        destroy_btn.click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for(state="visible")
        dialog.get_by_text("Files in your host Work directory are not deleted.", exact=False).wait_for()
        dialog.get_by_role("button", name="Cancel", exact=True).click()
        self.assertEqual(destroy_calls, [])

        # Confirm modal -> DELETE sent.
        destroy_btn.click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for(state="visible")
        dialog.get_by_role("button", name="Destroy", exact=True).click()
        self.app.wait_until(lambda: len(destroy_calls) == 1, "DELETE /workspaces/default/container to be called")
        page.unroute("**/api/v1/workspaces?*", idle_running_handler)
        page.unroute("**/api/v1/workspaces/default/container", handle_destroy)

        # 2. Workspace edit form: changing work_directory while container is running confirms before PATCH.
        patch_calls: list[dict] = []

        def handle_ws_detail(route) -> None:
            if route.request.method == "GET":
                resp = route.fetch()
                payload = resp.json()
                payload["container_state"] = "running"
                payload["container_active"] = False
                route.fulfill(response=resp, body=json.dumps(payload))
            elif route.request.method == "PATCH":
                patch_calls.append(json.loads(route.request.post_data or "{}"))
                resp = route.fetch()
                payload = resp.json()
                payload["container_state"] = "stopped"
                route.fulfill(response=resp, body=json.dumps(payload))
            else:
                route.continue_()

        page.route("**/api/v1/workspaces/default", handle_ws_detail)
        page = self.open("#/settings/workspaces/default")
        form = page.get_by_test_id("workspace-form")
        form.wait_for(state="visible")
        form.get_by_test_id("ws-edit-container-state").filter(has_text="Running").wait_for()

        work_dir_input = form.get_by_label("Work directory")
        orig_dir = work_dir_input.input_value()
        work_dir_input.fill("")
        form.get_by_test_id("ws-save").click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for(state="visible")
        dialog.get_by_text("Files in your host Work directory are not deleted.", exact=False).wait_for()
        dialog.get_by_role("button", name="Cancel", exact=True).click()
        self.assertEqual(patch_calls, [])

        form.get_by_test_id("ws-save").click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for(state="visible")
        dialog.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Workspace saved").wait_for()
        self.assertEqual(len(patch_calls), 1)
        page.unroute("**/api/v1/workspaces/default", handle_ws_detail)

        # Restore original work_directory.
        self.app.patch("/workspaces/default", {"work_directory": orig_dir})

        # 3. Container Profile edit form: changing compose_yaml shows confirmation modal before PATCH.
        self.app.post(
            "/container-profiles",
            {
                "name": "edit-confirm-prof",
                "display_name": "Edit Confirm Profile",
                "service": "agent",
                "compose_yaml": "services:\n  agent:\n    image: alpine:3.19\n",
            },
        )
        try:
            page = self.open("#/settings/container-profiles/edit-confirm-prof")
            cp_form = page.get_by_test_id("container-profile-form")
            cp_form.wait_for(state="visible")
            cp_form.get_by_test_id("container-profile-yaml").fill("services:\n  agent:\n    image: alpine:3.20\n")
            cp_form.get_by_test_id("container-profile-save").click()
            dialog = page.get_by_role("dialog")
            dialog.wait_for(state="visible")
            dialog.get_by_text("Files in your host Work directory are not deleted.", exact=False).wait_for()
            dialog.get_by_role("button", name="Save", exact=True).click()
            self.app.wait_until(
                lambda: "alpine:3.20" in self.app.get("/container-profiles/edit-confirm-prof")["compose_yaml"],
                "Container Profile compose_yaml to be updated after confirmation",
            )
        finally:
            self.app.call("DELETE", "/container-profiles/edit-confirm-prof")
