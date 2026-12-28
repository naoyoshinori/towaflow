"""Unified full-page Job Detail view: Task / Chat / Workflow log tabs, 48rem centered layout,
< Back navigation, URL routing & unknown-tab normalization, read-only Task doc-card
(Preview / Read-only Source / Copy / Status bar), live-update state retention, and 404 redirect.

Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import pytest

from tests.support.agents import add_agent, add_workflow, wait_for_job, wait_for_queue
from tests.support.browser import BrowserCase
from tests.support.screens import ChatScreen, JobDetailScreen, ShellScreen
from towaflow.infra.job_artifacts import artifact_directory, write_text

pytestmark = pytest.mark.domain_work


class JobDetailsTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "fail-agent", "fail")
        add_agent(cls.app, "hang-agent", "hang")
        cls.workspace = "history-ui"
        preset = cls.app.post("/agent-presets", {"name": "history-ok-agent", "agent_tool_name": "ok-agent"})
        cls.fail_preset = cls.app.post(
            "/agent-presets", {"name": "history-fail-agent", "agent_tool_name": "fail-agent"}
        )
        cls.hang_preset = cls.app.post(
            "/agent-presets", {"name": "history-hang-agent", "agent_tool_name": "hang-agent"}
        )
        cls.app.post(
            "/workspaces",
            {
                "name": cls.workspace,
                "display_name": cls.workspace,
                "work_directory": str(cls.app.work_directory),
            },
        )
        add_workflow(cls.app, cls.workspace, "verify")
        cls.app.patch(f"/workspaces/{cls.workspace}/queues/1", {"preset_id": preset["id"]})
        task = cls.app.post(
            f"/workspaces/{cls.workspace}/tasks", {"title": "Ship it", "content": "Some **bold** content"}
        )
        cls.job = cls.app.post(
            f"/workspaces/{cls.workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "workflow_name": "verify"},
        )
        cls.app.call("POST", f"/workspaces/{cls.workspace}/queues/1/start")
        wait_for_job(cls.app, cls.workspace, cls.job["number"], "completed")
        wait_for_queue(cls.app, cls.workspace, 1, "stopped")

    def open_task(self):
        page = self.open(f"#/w/{self.workspace}/history/{self.job['number']}")
        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="Ship it").wait_for()
        return page, detail

    def open_log(self):
        page, detail = self.open_task()
        detail.open_tab("Workflow log")
        detail.log.wait_for()
        return page, detail

    def crumb(self, page) -> str:
        return ShellScreen(page).breadcrumb_text()

    def test_the_task_tab_shows_doc_card_status_bar_and_48rem_layout(self):
        page, detail = self.open_task()
        page.set_viewport_size({"width": 1440, "height": 900})

        self.assertTrue(
            self.crumb(page).endswith(f"Run History / JOB#{self.job['number']} · Ship it"),
            self.crumb(page),
        )
        self.assertTrue(detail.back_button.is_visible())
        self.assertEqual(detail.status.inner_text().strip(), "Completed")
        self.assertEqual(detail.task_title.inner_text(), "Ship it")
        self.assertEqual(detail.task_markdown.locator("strong").inner_text(), "bold")
        self.assertEqual(detail.root.get_by_role("button", name="More for Job").count(), 0)

        # Status bar inside the Task doc-card
        foot = detail.task_footer
        self.assertEqual(foot.locator('[data-field="preset"]').inner_text(), "history-ok-agent")
        self.assertEqual(foot.locator('[data-field="preset"]').get_attribute("title"), "history-ok-agent")
        self.assertEqual(foot.locator('[data-field="workflow"]').inner_text(), "verify")
        self.assertEqual(foot.locator('[data-field="workflow"]').get_attribute("title"), "verify")
        self.assertEqual(foot.locator('[data-field="status"]').inner_text(), "Completed")
        finished = foot.locator('[data-field="finished-at"]')
        finished_text = finished.inner_text().strip()
        self.assertTrue(finished_text == "just now" or finished_text.endswith("ago"), finished_text)
        self.assertRegex(finished.get_attribute("title") or "", r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

        # Tab bar, Task card, and Workflow log all share the same 48rem (768px) centered content width
        self.assertTrue(detail.tabs_bar.is_visible())
        self.assertTrue(detail.collapse_tabs_button.is_visible())
        self.assertFalse(detail.expand_tabs_button.is_visible())
        self.assertAlmostEqual(detail.tabs_bar.bounding_box()["width"], 768, delta=2)
        self.assertAlmostEqual(detail.task_panel.get_by_test_id("doc-card").bounding_box()["width"], 768, delta=2)
        detail.open_tab("Workflow log")
        detail.log.wait_for()
        self.assertAlmostEqual(detail.log.bounding_box()["width"], 768, delta=2)

    def test_task_doc_card_preview_readonly_source_and_copy(self):
        page, detail = self.open_task()
        # Mock clipboard so we can verify copy writes task_content only
        page.evaluate("""() => {
            window.__copied = null;
            Object.defineProperty(navigator, 'clipboard', {
                value: { writeText: async (text) => { window.__copied = text; } },
                configurable: true,
            });
        }""")

        panel = detail.task_panel
        preview_btn = panel.get_by_role("button", name="Preview")
        source_btn = panel.get_by_role("button", name="Source (read-only)")
        copy_btn = panel.get_by_role("button", name="Copy task content")

        self.assertEqual(preview_btn.get_attribute("aria-pressed"), "true")
        self.assertEqual(source_btn.get_attribute("aria-pressed"), "false")
        self.assertTrue(panel.get_by_test_id("doc-card-actions").is_hidden())

        source_btn.click()
        area = detail.task_editor
        area.wait_for()
        self.assertIsNotNone(area.get_attribute("readonly"))
        self.assertEqual(area.input_value(), "Some **bold** content")
        self.assertEqual(source_btn.get_attribute("aria-pressed"), "true")

        copy_btn.click()
        self.app.wait_until(lambda: page.evaluate("window.__copied") == "Some **bold** content", "clipboard text")
        self.assertEqual(copy_btn.get_attribute("data-copied"), "true")

        preview_btn.click()
        detail.task_markdown.locator("strong", has_text="bold").wait_for()
        self.assertEqual(preview_btn.get_attribute("aria-pressed"), "true")

    def test_live_job_update_preserves_readonly_source_mode_and_scroll_position(self):
        queue = self.app.post(
            f"/workspaces/{self.workspace}/queues",
            {"name": "Scroll preserve queue", "preset_id": self.hang_preset["id"]},
        )["number"]
        long_body = "\n".join(f"Line {i:03d}: specification detail for live update test" for i in range(1, 121))
        task = self.app.post(
            f"/workspaces/{self.workspace}/tasks",
            {"title": "Long spec task", "content": long_body},
        )
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {
                "task_number": task["number"],
                "queue_number": queue,
                "preset_id": self.hang_preset["id"],
            },
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/start")
        try:
            wait_for_job(self.app, self.workspace, job["number"], "running")
            page = self.open(f"#/w/{self.workspace}/queue/{queue}/job/{job['number']}/task")
            detail = JobDetailScreen(page)
            detail.task_title.filter(has_text="Long spec task").wait_for()
            detail.task_panel.get_by_role("button", name="Source (read-only)").click()
            area = detail.task_editor
            area.wait_for()
            area.evaluate("el => { el.scrollTop = 240; }")
            before_scroll = area.evaluate("el => el.scrollTop")
            self.assertGreater(before_scroll, 0)

            # Trigger a live Job state transition via WebSocket (running -> cancelled)
            self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/cancel")
            wait_for_job(self.app, self.workspace, job["number"], "cancelled")
            wait_for_queue(self.app, self.workspace, queue, "stopped")

            detail.status.filter(has_text="Cancelled").wait_for()
            self.assertEqual(
                detail.task_footer.locator('[data-field="status"]').inner_text(),
                "Cancelled",
            )
            self.assertTrue(area.is_visible())
            self.assertEqual(area.evaluate("el => el.scrollTop"), before_scroll)
        finally:
            if self.app.get(f"/workspaces/{self.workspace}/jobs/{job['number']}")["state"] == "running":
                self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/cancel")
                wait_for_job(self.app, self.workspace, job["number"], "cancelled")
                wait_for_queue(self.app, self.workspace, queue, "stopped")

    def test_the_workflow_log_is_the_console_output(self):
        _, detail = self.open_log()

        detail.log.filter(has_text="verified").wait_for()
        log = detail.log.inner_text()

        self.assertTrue(log.startswith("$ "), log)
        self.assertIn("verified", log)
        self.assertIn("[exit code 0 after", log)
        self.assertNotIn('"stdout"', log)

    def test_large_multipart_ansi_log_shows_clean_latest_output(self):
        task = self.app.post(f"/workspaces/{self.workspace}/tasks", {"title": "Huge log", "content": ""})
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "workflow_name": "verify"},
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/1/start")
        wait_for_job(self.app, self.workspace, job["number"], "completed")
        wait_for_queue(self.app, self.workspace, 1, "stopped")

        directory = artifact_directory(str(self.app.work_directory), self.workspace, job["number"])
        write_text(directory, "workflow.log", "VERY-EARLY-HEAD\n" + ("chunk-line\n" * 26000))
        write_text(directory, "workflow.log.1", "\x1b[32mLATEST-PASS\x1b[0m\n")

        page = self.open(f"#/w/{self.workspace}/history/{job['number']}/log")
        detail = JobDetailScreen(page)
        detail.log.filter(has_text="LATEST-PASS").wait_for()
        log = detail.log.inner_text()
        meta = detail.log_meta.inner_text()

        self.assertIn("LATEST-PASS", log)
        self.assertNotIn("\x1b[", log)
        self.assertNotIn("VERY-EARLY-HEAD", log)
        self.assertIn("Showing latest output", meta)

    def test_tab_switching_uses_replace_route_and_preserves_chat_draft(self):
        page = self.open(f"#/w/{self.workspace}/history")
        row = page.get_by_role("table").locator(f'tbody tr[data-key="{self.job["number"]}"]')
        row.wait_for()
        row.click()

        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="Ship it").wait_for()
        self.assertFalse(page.get_by_role("complementary", name="Job details").is_visible())
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{self.job['number']}/task"), page.url)

        detail.open_tab("Chat")
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{self.job['number']}/chat"), page.url)
        box = detail.root.get_by_label("Message to the agent")
        box.wait_for()
        box.fill("Unsent draft text")

        detail.open_tab("Workflow log")
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{self.job['number']}/log"), page.url)
        detail.log.filter(has_text="verified").wait_for()

        detail.open_tab("Chat")
        self.assertEqual(detail.root.get_by_label("Message to the agent").input_value(), "Unsent draft text")

        # Browser Back returns directly to Run History list (tab switches used replaceRoute)
        page.go_back()
        row.wait_for()
        self.assertEqual(self.crumb(page).split(" / ")[-1], "Run History")

    def test_direct_urls_tab_normalization_reload_and_404_redirect(self):
        # Tab omitted -> normalized to task
        page = self.open(f"#/w/{self.workspace}/history/{self.job['number']}")
        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="Ship it").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{self.job['number']}/task"), page.url)

        # Invalid tab -> normalized to task
        page = self.open(f"#/w/{self.workspace}/history/{self.job['number']}/unknown")
        detail.task_title.filter(has_text="Ship it").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{self.job['number']}/task"), page.url)

        # Direct log tab + reload preserves log tab
        page = self.open(f"#/w/{self.workspace}/history/{self.job['number']}/log")
        detail.log.filter(has_text="verified").wait_for()
        page.reload()
        detail.log.filter(has_text="verified").wait_for()
        self.assertEqual(detail.tab("Workflow log").get_attribute("aria-selected"), "true")

        # Non-existent Job -> redirects to Run History returnRoute
        page = self.open(f"#/w/{self.workspace}/history/999999/task")
        page.get_by_role("table").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history"), page.url)
        self.problems.clear()  # intentional 404 response on deleted/missing Job

    def test_switching_source_between_queue_and_history_for_same_job_updates_context(self):
        # Open via Queue -> defaults to Chat tab with Queue breadcrumb & < Back to Queue
        page = self.open(f"#/w/{self.workspace}/queue/1/job/{self.job['number']}")
        detail = JobDetailScreen(page)
        shell = ShellScreen(page)
        detail.root.get_by_label("Message to the agent").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/queue/1/job/{self.job['number']}/chat"), page.url)
        self.assertFalse(detail.tabs_bar.is_visible())
        self.assertTrue(detail.expand_tabs_button.is_visible())
        detail.expand_tabs_button.click()
        self.assertEqual(detail.tab("Chat").get_attribute("aria-selected"), "true")
        self.assertIn("Queues /", self.crumb(page))
        crumb_link = shell.breadcrumb.get_by_role("link")
        self.assertEqual(crumb_link.get_attribute("href"), f"#/w/{self.workspace}/queue/1")

        # Switch to Task tab from Queue
        detail.open_tab("Task")
        detail.task_title.filter(has_text="Ship it").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/queue/1/job/{self.job['number']}/task"), page.url)

        # Open the exact same Job via Run History -> remounts with History context & defaults to Task
        page.goto(f"{page.url.split('#')[0]}#/w/{self.workspace}/history/{self.job['number']}")
        self.app.wait_until(
            lambda: crumb_link.get_attribute("href") == f"#/w/{self.workspace}/history",
            "breadcrumb link to update to Run History",
        )
        self.assertIn("Run History /", self.crumb(page))
        self.assertTrue(detail.tabs_bar.is_visible())
        self.assertTrue(detail.collapse_tabs_button.is_visible())
        self.assertEqual(detail.tab("Task").get_attribute("aria-selected"), "true")

        # < Back button returns safely to Run History
        detail.go_back()
        page.get_by_role("table").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history"), page.url)

    def test_router_parse_job_detail_route_covers_history_and_queue(self):
        page = self.open(f"#/w/{self.workspace}/history")
        results = page.evaluate("""async () => {
            const r = await import('/js/core/router.js');
            return {
                histDefault: r.parseJobDetailRoute(['w', 'demo', 'history', '12']),
                histChat: r.parseJobDetailRoute(['w', 'demo', 'history', '12', 'chat']),
                histInvalid: r.parseJobDetailRoute(['w', 'demo', 'history', '12', 'bogus']),
                queueDefault: r.parseJobDetailRoute(['w', 'demo', 'queue', '3', 'job', '12']),
                queueLog: r.parseJobDetailRoute(['w', 'demo', 'queue', '3', 'job', '12', 'log']),
                queueInvalid: r.parseJobDetailRoute(['w', 'demo', 'queue', '3', 'job', '12', 'nope']),
                nonJob: r.parseJobDetailRoute(['w', 'demo', 'history']),
                queueList: r.parseJobDetailRoute(['w', 'demo', 'queue', '3']),
            };
        }""")
        self.assertEqual(results["histDefault"]["source"], "history")
        self.assertEqual(results["histDefault"]["tab"], "task")
        self.assertTrue(results["histDefault"]["needsNormalize"])
        self.assertEqual(results["histDefault"]["canonicalHash"], "#/w/demo/history/12/task")
        self.assertEqual(results["histDefault"]["returnRoute"], "#/w/demo/history")

        self.assertEqual(results["histChat"]["tab"], "chat")
        self.assertFalse(results["histChat"]["needsNormalize"])

        self.assertEqual(results["histInvalid"]["tab"], "task")
        self.assertTrue(results["histInvalid"]["needsNormalize"])

        self.assertEqual(results["queueDefault"]["source"], "queue")
        self.assertEqual(results["queueDefault"]["queueNumber"], "3")
        self.assertEqual(results["queueDefault"]["jobNumber"], "12")
        self.assertEqual(results["queueDefault"]["tab"], "chat")
        self.assertTrue(results["queueDefault"]["needsNormalize"])
        self.assertEqual(results["queueDefault"]["canonicalHash"], "#/w/demo/queue/3/job/12/chat")
        self.assertEqual(results["queueDefault"]["returnRoute"], "#/w/demo/queue/3")

        self.assertEqual(results["queueLog"]["tab"], "log")
        self.assertFalse(results["queueLog"]["needsNormalize"])

        self.assertEqual(results["queueInvalid"]["tab"], "chat")
        self.assertTrue(results["queueInvalid"]["needsNormalize"])

        self.assertIsNone(results["nonJob"])
        self.assertIsNone(results["queueList"])
        self.assertNotEqual(results["histDefault"]["key"], results["queueDefault"]["key"])

    def test_queue_inherited_workflow_shows_log_even_when_job_workflow_override_is_null(self):
        # Configure Queue 1 with a default workflow and create a Job without a Job-level workflow_name override.
        self.app.patch(f"/workspaces/{self.workspace}/queues/1", {"workflow_name": "verify"})
        try:
            task = self.app.post(
                f"/workspaces/{self.workspace}/tasks",
                {"title": "Inherited workflow task", "content": "Run with Queue default workflow"},
            )
            inherited_job = self.app.post(
                f"/workspaces/{self.workspace}/jobs",
                {"task_number": task["number"], "queue_number": 1},
            )
            self.app.call("POST", f"/workspaces/{self.workspace}/queues/1/start")
            done = wait_for_job(self.app, self.workspace, inherited_job["number"], "completed")
            wait_for_queue(self.app, self.workspace, 1, "stopped")
        finally:
            self.app.patch(f"/workspaces/{self.workspace}/queues/1", {"workflow_name": None})

        self.assertEqual(done["workflow"]["name"], "verify")
        self.assertEqual(done["workflow_result"], "passed")

        page = self.open(f"#/w/{self.workspace}/history/{inherited_job['number']}/log")
        detail = JobDetailScreen(page)
        detail.log.filter(has_text="verified").wait_for()
        log = detail.log.inner_text()
        self.assertTrue(log.startswith("$ "), log)
        self.assertIn("verified", log)
        self.assertIn("[exit code 0 after", log)

        # Task tab status bar reflects the snapshotted Workflow resolved at Job start.
        detail.open_tab("Task")
        self.assertIn("verify", detail.task_panel.locator('[data-field="workflow"]').inner_text())

    def test_workflow_unset_hides_log_tab_and_redirects_direct_log_links(self):
        task = self.app.post(f"/workspaces/{self.workspace}/tasks", {"title": "No workflow job", "content": ""})
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1},
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/1/start")
        done = wait_for_job(self.app, self.workspace, job["number"], "completed")
        wait_for_queue(self.app, self.workspace, 1, "stopped")
        self.assertIsNone(done["workflow"])

        # Direct Run History /log link redirects to /task and hides the Workflow log tab
        page = self.open(f"#/w/{self.workspace}/history/{job['number']}/log")
        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="No workflow job").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/history/{job['number']}/task"), page.url)
        self.assertTrue(detail.tab("Workflow log").is_hidden())
        self.assertEqual(detail.tabs.all_inner_texts(), ["Task", "Chat"])

        # Task tab status bar shows "Workflow" (unset) after start, matching Queue footer
        self.assertEqual(detail.task_panel.locator('[data-field="workflow"]').inner_text(), "Workflow")

        # Direct Queue /log link redirects to /chat and hides the Workflow log tab
        page = self.open(f"#/w/{self.workspace}/queue/1/job/{job['number']}/log")
        detail.root.get_by_label("Message to the agent").wait_for()
        self.assertTrue(page.url.endswith(f"#/w/{self.workspace}/queue/1/job/{job['number']}/chat"), page.url)
        self.assertTrue(detail.tab("Workflow log").is_hidden())

    def test_workflow_log_shows_waiting_before_workflow_starts(self):
        queue = self.app.post(f"/workspaces/{self.workspace}/queues", {"name": "Waiting workflow queue"})["number"]
        task = self.app.post(f"/workspaces/{self.workspace}/tasks", {"title": "Running agent", "content": ""})
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {
                "task_number": task["number"],
                "queue_number": queue,
                "preset_id": self.hang_preset["id"],
                "workflow_name": "verify",
            },
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/start")
        try:
            wait_for_job(self.app, self.workspace, job["number"], "running")
            page = self.open(f"#/w/{self.workspace}/queue/{queue}/job/{job['number']}/log")
            detail = JobDetailScreen(page)
            self.assertEqual(detail.status.inner_text().strip(), "Running")
            self.assertFalse(detail.tab("Workflow log").is_hidden())
            detail.log.filter(has_text="Waiting for Workflow to start…").wait_for()
        finally:
            self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/cancel")
            wait_for_job(self.app, self.workspace, job["number"], "cancelled")
            wait_for_queue(self.app, self.workspace, queue, "stopped")

    def test_workflow_log_shows_did_not_run_when_agent_failed_before_workflow(self):
        queue = self.app.post(f"/workspaces/{self.workspace}/queues", {"name": "Failed agent queue"})["number"]
        task = self.app.post(f"/workspaces/{self.workspace}/tasks", {"title": "Agent fails early", "content": ""})
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {
                "task_number": task["number"],
                "queue_number": queue,
                "preset_id": self.fail_preset["id"],
                "workflow_name": "verify",
            },
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/{queue}/start")
        done = wait_for_job(self.app, self.workspace, job["number"], "failed")
        wait_for_queue(self.app, self.workspace, queue, "stopped")
        self.assertEqual(done["workflow"]["name"], "verify")
        self.assertIsNone(done["workflow_result"])

        page = self.open(f"#/w/{self.workspace}/history/{job['number']}/log")
        detail = JobDetailScreen(page)
        detail.status.filter(has_text="Failed").wait_for()
        self.assertEqual(detail.status.inner_text().strip(), "Failed")
        self.assertFalse(detail.tab("Workflow log").is_hidden())
        detail.log.filter(has_text="The Workflow did not run.").wait_for()

    def test_workflow_log_shows_missing_when_log_file_is_deleted_after_workflow_ran(self):
        task = self.app.post(f"/workspaces/{self.workspace}/tasks", {"title": "Missing log file", "content": ""})
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "workflow_name": "verify"},
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/1/start")
        done = wait_for_job(self.app, self.workspace, job["number"], "completed")
        wait_for_queue(self.app, self.workspace, 1, "stopped")
        self.assertEqual(done["workflow_result"], "passed")

        directory = artifact_directory(str(self.app.work_directory), self.workspace, job["number"])
        for path in directory.glob("workflow.log*"):
            path.unlink()

        page = self.open(f"#/w/{self.workspace}/history/{job['number']}/log")
        detail = JobDetailScreen(page)
        self.assertFalse(detail.tab("Workflow log").is_hidden())
        detail.log.filter(has_text="Workflow log file is missing.").wait_for()
        self.problems.clear()  # intentional 404 response when workflow.log was removed from disk

    def test_tabs_collapse_toggle_and_edge_scrollbars_for_chat_and_workflow_log(self):
        task = self.app.post(
            f"/workspaces/{self.workspace}/tasks",
            {"title": "Scroll layout check", "content": "Task body"},
        )
        job = self.app.post(
            f"/workspaces/{self.workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "workflow_name": "verify"},
        )
        self.app.call("POST", f"/workspaces/{self.workspace}/queues/1/start")
        wait_for_job(self.app, self.workspace, job["number"], "completed")
        wait_for_queue(self.app, self.workspace, 1, "stopped")

        directory = artifact_directory(str(self.app.work_directory), self.workspace, job["number"])
        long_line = "LONG_TOKEN_" + ("x" * 240)
        write_text(
            directory,
            "workflow.log",
            "\n".join(f"line {i:03d} {long_line}" for i in range(1, 140)) + "\nEND-MARKER\n",
        )

        # Queue -> Chat opens with tabs collapsed; toggling expands and collapses cleanly
        page = self.open(f"#/w/{self.workspace}/queue/1/job/{job['number']}")
        page.set_viewport_size({"width": 1440, "height": 900})
        detail = JobDetailScreen(page)
        detail.root.get_by_label("Message to the agent").wait_for()
        self.assertFalse(detail.tabs_bar.is_visible())
        self.assertTrue(detail.expand_tabs_button.is_visible())

        # Chat scroll container extends to the right edge of the center panel (matching Chat screen)
        panel_box = ShellScreen(page).center_panel.bounding_box()
        chat_scroll = ChatScreen(detail.chat_panel).scroller
        chat_scroll.wait_for()
        chat_scroll_box = chat_scroll.bounding_box()
        self.assertAlmostEqual(
            chat_scroll_box["x"] + chat_scroll_box["width"],
            panel_box["x"] + panel_box["width"],
            delta=2,
        )

        # Expand tabs, then collapse again via the chevron buttons
        detail.expand_tabs_button.click()
        self.assertTrue(detail.tabs_bar.is_visible())
        self.assertTrue(detail.collapse_tabs_button.is_visible())
        self.assertFalse(detail.expand_tabs_button.is_visible())

        detail.collapse_tabs_button.click()
        self.assertFalse(detail.tabs_bar.is_visible())
        self.assertTrue(detail.expand_tabs_button.is_visible())

        # Switch to Workflow log: panel-edge vertical scroll, wrapped lines, auto-scrolled to bottom
        detail.open_tab("Workflow log")
        detail.log.filter(has_text="END-MARKER").wait_for()
        log_pane_box = detail.log_panel.bounding_box()
        self.assertAlmostEqual(
            log_pane_box["x"] + log_pane_box["width"],
            panel_box["x"] + panel_box["width"],
            delta=2,
        )
        self.assertAlmostEqual(detail.log.bounding_box()["width"], 768, delta=2)
        self.assertEqual(detail.log.evaluate("el => getComputedStyle(el).whiteSpace"), "pre-wrap")
        self.assertLessEqual(
            detail.log.evaluate("el => el.scrollWidth"),
            detail.log.evaluate("el => el.clientWidth") + 2,
        )
        self.assertGreater(
            detail.log_panel.evaluate("el => el.scrollHeight"),
            detail.log_panel.evaluate("el => el.clientHeight"),
        )
        self.assertGreater(detail.log_panel.evaluate("el => el.scrollTop"), 0)
