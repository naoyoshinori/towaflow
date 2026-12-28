"""What the screens offer to each role (docs/api-tokens.md):
a `viewer` credential looks and changes nothing and never sends the automatic dismissal of a completed Job's notice;
a `user` credential changes Tasks, Chats, Queues, Workflows, Knowledge, and Presets inside its allowed Workspaces
but cannot access admin-only screens (Tokens, Audit, Runtime, Agent Tool creation);
an `admin` credential manages Tokens, Agent Tools, and System settings across every Workspace.

Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import pytest

from tests.support.agents import add_agent, add_chat_agent, wait_for_job
from tests.support.browser import BrowserCase
from tests.support.screens import SignInScreen

pytestmark = pytest.mark.domain_platform


class RolesUiTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_chat_agent(cls.app, "echo-agent", "echo")

    def sign_in_as(self, secret: str, path: str):
        """A fresh session for `secret` on `path` (a hash address), with no cookie of the Daemon's own."""
        self.page.context.clear_cookies()
        self.page.goto(self.app.address.split("#")[0])
        SignInScreen(self.page).sign_in(secret)
        self.page.get_by_role("button", name="Settings", exact=True).wait_for()
        # the sign-in page asks before there is a session
        self.problems[:] = [p for p in self.problems if "401" not in p]
        self.page.goto(self.app.address.split("#")[0] + path)
        return self.page

    def with_role(self, role: str, stem: str):
        name = self.workspace("echo-agent", defaults={"job_agent": "ok-agent"})
        secret = self.app.make_token(f"{stem}-{name}", role, [name] if role != "admin" else ["*"])
        return name, secret

    def test_a_system_page_the_credential_may_not_open_is_replaced_by_its_first_allowed_page(self):
        name, secret = self.with_role("user", "set")
        page = self.sign_in_as(secret, "#/settings/tokens")

        page.wait_for_url("**/#/settings/general")
        links = page.get_by_role("navigation", name="Settings sections").get_by_role("link").all_inner_texts()
        self.assertNotIn("Personal access tokens", [t.strip() for t in links])
        self.assertNotIn("Runtime", [t.strip() for t in links])

    def test_a_user_credential_may_add_workflows_and_a_viewer_credential_only_sees_them(self):
        name, secret = self.with_role("user", "usr")
        page = self.sign_in_as(secret, f"#/w/{name}/settings/instructions")
        page.get_by_test_id("doc-card").wait_for(state="visible")
        page.get_by_role("button", name="Create AGENTS.md", exact=True).wait_for(state="visible")
        self.assertEqual(page.get_by_role("tablist").count(), 0)  # a page of the Workspace has no tabs
        page.goto(page.url.split("#")[0] + f"#/w/{name}/settings/workflows")
        page.get_by_role("button", name="New", exact=True).wait_for()

        self.app.post(
            f"/workspaces/{name}/workflows",
            {"name": "lint", "display_name": "Lint", "type": "command", "config": {"command": "true", "options": ""}},
        )
        page = self.sign_in_as(self.app.make_token(f"vw-{name}", "viewer", [name]), f"#/w/{name}/settings/workflows")
        page.get_by_text("Lint", exact=True).first.wait_for()  # the list is seen
        self.assertEqual(page.get_by_role("button", name="New", exact=True).count(), 0)

    def test_a_viewer_credential_sees_the_tasks_but_is_offered_no_way_to_change_them(self):
        name, secret = self.with_role("viewer", "ro")
        self.app.post(f"/workspaces/{name}/tasks", {"title": "Look only", "content": ""})

        page = self.sign_in_as(secret, f"#/w/{name}/tasks")

        page.get_by_text("Look only").first.wait_for()
        self.assertEqual(page.get_by_role("button", name="New").count(), 0)
        page.get_by_text("Look only").first.dblclick()
        self.assertEqual(page.get_by_label("Task title").count(), 0)  # the title is not editable
        self.assertTrue(page.get_by_role("button", name="Add to Queue").first.is_disabled())

    def test_a_user_credential_can_add_a_task_and_start_the_queue_but_not_create_agent_tools(self):
        name, secret = self.with_role("user", "rw")

        page = self.sign_in_as(secret, f"#/w/{name}/tasks")

        page.get_by_role("button", name="New", exact=True).wait_for()
        page = self.sign_in_as(secret, f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start", exact=True).wait_for()
        page = self.sign_in_as(secret, "#/agents/tools")
        page.get_by_role("table", name="Agent Tools list").wait_for()
        self.assertEqual(page.get_by_role("button", name="New", exact=True).count(), 0)

    def test_a_viewer_credential_cannot_start_a_chat_or_send_a_message(self):
        name, secret = self.with_role("viewer", "ro")
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})["number"]
        self.app.post(f"/workspaces/{name}/chats/{number}/messages", {"role": "user", "content": "An earlier message"})

        page = self.sign_in_as(secret, f"#/w/{name}/chat/{number}")

        page.get_by_text("An earlier message", exact=True).wait_for()
        self.assertTrue(page.get_by_label("Message to the agent").is_disabled())
        self.assertTrue(page.get_by_role("button", name="Send (Ctrl+Enter)").is_disabled())
        self.sign_in_as(secret, f"#/w/{name}/chat")
        page.get_by_text("cannot start a Chat").wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").count(), 0)

    def test_a_viewer_credential_closes_a_completed_jobs_notice_on_the_screen_and_sends_no_dismissal(self):
        name, secret = self.with_role("viewer", "ro")
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Quick", "content": ""})
        number = self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})["number"]
        sent: list[str] = []
        self.page.on("request", lambda r: sent.append(r.url) if r.method == "POST" and "/dismiss" in r.url else None)
        page = self.sign_in_as(secret, f"#/w/{name}/tasks")

        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, number, "completed")

        page.get_by_text(f"Job #{number} completed").wait_for()
        page.get_by_text(f"Job #{number} completed").wait_for(state="detached", timeout=15000)  # the toast ends itself
        self.assertEqual(sent, [])

    def test_the_token_form_makes_a_scoped_user_token_and_warns_for_admin(self):
        name = self.workspace(None)
        page = self.open(f"#/w/{name}/tasks")
        self.open_settings("System settings", "Personal access tokens")
        token = f"form-{name}"

        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_role("button", name="Create", exact=True).wait_for()
        self.fill_form(page, {"Name": token})
        warning = page.get_by_role("status").filter(has_text="run commands")
        self.assertTrue(warning.is_hidden())
        role_select = page.get_by_label("Role", exact=True)
        everywhere = page.get_by_role("checkbox", name="Every Workspace (*)")
        role_select.select_option("admin")
        self.assertTrue(warning.is_visible())
        self.assertTrue(everywhere.is_disabled())

        role_select.select_option("user")
        self.assertTrue(warning.is_hidden())
        everywhere.uncheck()
        page.get_by_role("checkbox", name=name).check()
        page.get_by_role("button", name="Create", exact=True).click()

        page.get_by_test_id("token-secret-modal").wait_for()
        page.get_by_test_id("token-secret").wait_for()
        stored = next(t for t in self.app.get("/tokens")["items"] if t["name"] == token)
        self.assertEqual(stored["role"], "user")
        self.assertEqual(stored["workspaces"], [name])

    def test_create_task_from_knowledge_uses_allowed_workspace_for_scoped_user(self):
        other, allowed = self.workspace(None), self.workspace(None)
        secret = self.app.make_token(f"kn-{allowed}", "user", [allowed])
        self.app.post("/knowledge", {"type": "task", "title": f"Template {allowed}", "content": "x"})
        page = self.sign_in_as(secret, "#/knowledge")

        page.get_by_role("tab", name="Task template").click()
        page.get_by_test_id("knowledge-card").filter(has_text=f"Template {allowed}").get_by_role(
            "button", name="More actions"
        ).click()
        page.get_by_role("menuitem", name="New Task").click()

        page.wait_for_function(f"() => location.hash.startsWith('#/w/{allowed}/tasks/')")
        self.assertEqual(len(self.app.get(f"/workspaces/{allowed}/tasks")["items"]), 1)
        self.assertEqual(len(self.app.get(f"/workspaces/{other}/tasks")["items"]), 0)
