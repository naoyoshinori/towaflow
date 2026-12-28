"""Browser scenarios: Playwright against a real daemon on a temporary home.

A scenario subclasses ``BrowserCase`` and gets ``self.app`` (a ``RunningApp``) and ``self.page`` (a signed-in page).
The case is skipped, and reported as skipped, when Playwright or Chromium is not available; it never counts as
passed. Console errors and uncaught page errors fail the scenario at the end.

Use only basic Playwright calls (navigate, role and label locators, click, fill, expect-style waits, read text):
the Playwright in a development session can be a different version from the pinned one, and CI decides.
"""

from __future__ import annotations

import atexit
import contextlib
import unittest
from typing import Any

from tests.support.diagnostics import (
    capture_browser_failure_artifacts,
    capture_daemon_log_tail,
    results_dir_from_env,
    unittest_case_failed,
    unittest_case_nodeid,
)
from tests.support.env.app import RunningApp
from tests.support.env.daemon import requires_linux
from tests.support.levels import deep
from tests.support.screens import ShellScreen

sync_playwright: Any
PlaywrightError: type[Exception]
try:
    from playwright.sync_api import Error as _PlaywrightError
    from playwright.sync_api import sync_playwright as _sync_playwright

    sync_playwright = _sync_playwright
    PlaywrightError = _PlaywrightError
except ImportError:  # not installed: every browser case is skipped
    sync_playwright = None
    PlaywrightError = Exception

_NOT_AVAILABLE = (
    "Playwright is not installed (pip install -r requirements-dev.txt; python -m playwright install chromium)"
)
WAIT_MS = 10_000  # the longest a locator waits before the scenario fails

_SHARED_PLAYWRIGHT = None
_SHARED_BROWSER = None


def has_shared_browser() -> bool:
    """Return True while this worker process holds an active Playwright/Chromium instance."""
    return _SHARED_PLAYWRIGHT is not None or _SHARED_BROWSER is not None


def close_shared_browser() -> None:
    """Close the worker-shared Chromium browser and stop Playwright's sync event loop.

    Worker lifecycle:
    - Started lazily on the first ``BrowserCase`` in a worker and reused across consecutive
      ``BrowserCase`` classes in that worker.
    - Released before any non-``BrowserCase`` test runs in the same worker (see
      ``tests/conftest.py::pytest_runtest_setup``) so Playwright's active asyncio loop never
      leaks into subsequent ``asyncio.run()`` tests.
    - Also closed at ``pytest_sessionfinish`` (with ``atexit`` as a final safety net).
    """
    global _SHARED_PLAYWRIGHT, _SHARED_BROWSER
    browser, _SHARED_BROWSER = _SHARED_BROWSER, None
    playwright, _SHARED_PLAYWRIGHT = _SHARED_PLAYWRIGHT, None
    if browser is not None:
        with contextlib.suppress(Exception):
            browser.close()
    if playwright is not None:
        with contextlib.suppress(Exception):
            playwright.stop()


atexit.register(close_shared_browser)


def _shared_browser():
    global _SHARED_PLAYWRIGHT, _SHARED_BROWSER
    if sync_playwright is None:
        raise unittest.SkipTest(_NOT_AVAILABLE)
    if _SHARED_BROWSER is not None and _SHARED_BROWSER.is_connected():
        return _SHARED_BROWSER
    close_shared_browser()
    pw = sync_playwright().start()
    try:
        browser = _launch(pw)
    except BaseException:
        pw.stop()
        raise
    _SHARED_PLAYWRIGHT = pw
    _SHARED_BROWSER = browser
    return browser


def _launch(playwright):
    try:
        return playwright.chromium.launch()
    except PlaywrightError as error:  # the browser binary is missing
        raise unittest.SkipTest(f"Chromium is not available ({str(error).splitlines()[0]})") from error


def chip(page, name: str, *, panel: bool = False):
    """A filter chip under the search field of a list, by its text: the one of the screen, or with `panel` the one of
    the Chats in the left panel."""
    scope = page.locator("nav.left-panel" if panel else "#view")
    return scope.locator("label.chip, button.chip", has_text=name).first


@deep
@requires_linux
class BrowserCase(unittest.TestCase):
    """One daemon per class and one shared browser process; a fresh context (and page) per test."""

    app: RunningApp
    _browser: Any
    _workspaces = 0
    # Most screens under test are about Queues and Jobs; a class sets False to test the default
    # (Background automation off).
    background_automation = True

    @classmethod
    def setUpClass(cls):
        cls._browser = _shared_browser()
        cls.app = RunningApp()
        try:
            cls.app.start()
            cls.app.patch(
                "/client-preferences/towaflow.web",
                {"values": {"background_automation": cls.background_automation}},
            )
        except BaseException:
            cls.app.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        with contextlib.suppress(Exception):
            cls.app.stop()

    # Playwright evaluates the strings of wait_for_function with eval, which the page's Content-Security-Policy refuses;
    # a case that checks the policy itself sets this to False and waits only with locators.
    bypass_csp = True

    def setUp(self):
        self.context = self._browser.new_context(
            color_scheme="light", locale="en-US", timezone_id="UTC", bypass_csp=self.bypass_csp
        )
        self.context.set_default_timeout(WAIT_MS)
        self._tracing_active = False
        if results_dir_from_env() is not None:
            self.context.tracing.start(screenshots=False, snapshots=True)
            self._tracing_active = True
        self.page = self.context.new_page()
        self.problems: list[str] = []
        self._console_log: list[str] = []
        self._runtime_secrets: set[str] = set()

        def on_pageerror(error) -> None:
            line = f"page error: {error}"
            self.problems.append(line)
            self._console_log.append(line)

        def native_dialog(dialog):  # a screen asks with its own dialog (confirmDialog), never the browser's
            line = f"browser dialog: {dialog.message}"
            self.problems.append(line)
            self._console_log.append(line)
            dialog.dismiss()

        def on_console(message) -> None:
            self._console_log.append(f"console.{message.type}: {message.text}")
            if message.type == "error":
                self.problems.append(f"console error: {message.text}")

        self.page.on("pageerror", on_pageerror)
        self.page.on("dialog", native_dialog)
        self.page.on("console", on_console)
        self.addCleanup(self._finish)

    def _collect_runtime_secrets(self) -> tuple[str, ...]:
        secrets_set = set(getattr(self, "_runtime_secrets", ()))
        daemon = getattr(self.app, "daemon", None)
        token = getattr(daemon, "token", "")
        if isinstance(token, str) and token:
            secrets_set.add(token)
        with contextlib.suppress(Exception):
            for cookie in self.context.cookies():
                val = cookie.get("value")
                if isinstance(val, str) and val:
                    secrets_set.add(val)
        self._runtime_secrets = secrets_set
        return tuple(secrets_set)

    def _finish(self):
        failed = bool(self.problems) or unittest_case_failed(self)
        try:
            if failed and results_dir_from_env() is not None:
                nodeid = unittest_case_nodeid(self)
                daemon = getattr(self.app, "daemon", None)
                extra_secrets = self._collect_runtime_secrets()
                capture_browser_failure_artifacts(
                    nodeid,
                    context=self.context,
                    console_lines=self._console_log,
                    extra_secrets=extra_secrets,
                    tracing_active=self._tracing_active,
                )
                capture_daemon_log_tail(nodeid, daemon, extra_secrets=extra_secrets)
                self._tracing_active = False
            elif self._tracing_active:
                with contextlib.suppress(Exception):
                    self.context.tracing.stop()
                self._tracing_active = False
        finally:
            self.context.close()
        self.assertEqual(self.problems, [], "the browser reported errors")

    def open_settings(self, window: str = "Workspace settings", tab: str | None = None):
        """Open the settings screen from the Settings menu, then a page of its navigation."""
        nav = self.page.get_by_role("navigation", name="Settings sections")
        if window == "System settings" and tab in ("Agents", "Presets"):
            target = "#/agents/tools" if tab == "Agents" else "#/agents/presets"
            self.open(target)
            self.page.locator("#view h1").first.wait_for(state="attached")
            return self.page
        if (
            "/settings/" not in self.page.url
        ):  # the settings screen has no Settings button: its navigation reaches every page
            self.page.get_by_role("button", name="Settings", exact=True).click()
            self.page.get_by_role("menuitem", name="Settings", exact=True).click()
        nav.wait_for()
        if tab:
            link = nav.get_by_role("link", name=tab, exact=True)
            link.click()
            link.and_(self.page.locator("[aria-current=page]")).wait_for()
        self.page.locator("#view > *").first.wait_for()
        return self.page

    @property
    def screen(self):
        """Everything of the screen being shown: the left, center and right panels."""
        return ShellScreen(self.page).root

    def switch_workspace(self, title: str):
        """Choose a Workspace from the Settings menu (Current Workspace)."""
        ShellScreen(self.page).switch_workspace(title)

    def sign_out(self):
        ShellScreen(self.page).sign_out()

    def fill_form(self, page, values: dict[str, str]) -> None:
        """Fill labelled form fields."""
        for label, text in values.items():
            page.get_by_label(label, exact=True).fill(text)

    def choose_from_menu(self, page, trigger, item: str) -> None:
        """Open the menu of ``trigger`` and press ``item``."""
        trigger.click()
        entry = page.get_by_role("menuitem", name=item)
        entry.wait_for()
        entry.click()

    def open(self, fragment: str = "", *, via_token: bool = False):
        """Open the UI signed in, then go to ``fragment`` (for example ``#/w/demo``).

        By default, signs in via a session cookie so the target screen opens in a single navigation. Pass
        ``via_token=True`` to test the ``#token=`` launch-address sign-in flow.
        """
        base = self.app.address.split("#")[0]
        ready = self.page.locator('[data-testid="app-shell"], [data-testid="sign-in-page"]').first
        if via_token:
            self.page.goto(self.app.address)
            self.page.wait_for_function("!location.hash.includes('token=')")  # the page signed in and cleared the token
            if fragment:
                self.page.goto(base + fragment)
                ready.wait_for(timeout=25000)
        else:
            if self.page.url.startswith(base):
                self.page.goto("about:blank")
            cookie_name, cookie_value = self.app.sign_in().split("=", 1)
            self._runtime_secrets.add(cookie_value)
            shell = self.page.get_by_test_id("app-shell")
            for attempt in range(2):
                self.context.add_cookies([{"name": cookie_name, "value": cookie_value, "url": base}])
                self.context.cookies([base])  # round-trip forces Chromium's NetworkService cookie store to flush
                try:
                    self.page.goto(base + fragment)
                    ready.wait_for(timeout=25000)
                    if shell.is_visible():
                        break
                    # Chromium occasionally drops the first cookie fetch on a fresh context; retry cleanly once.
                    if attempt == 0:
                        self.problems[:] = [p for p in self.problems if "401 (Unauthorized)" not in p]
                        self.page.goto("about:blank")
                        continue
                except Exception:
                    if attempt == 1:
                        raise
                    self.page.goto("about:blank")
        return self.page

    def ensure_preset(self, agent_name: str, *, name: str | None = None) -> int:
        preset_name = name or f"Preset: {agent_name}"
        existing = self.app.get("/agent-presets")["items"]
        for item in existing:
            tool = item.get("agent_tool")
            if tool and tool.get("name") == agent_name and item.get("name") == preset_name:
                return item["id"]
        created = self.app.post("/agent-presets", {"name": preset_name, "agent_tool_name": agent_name})
        return created["id"]

    def workspace(self, agent: str | None = None, **fields) -> str:
        """Create a Workspace of its own and return its name, so a test never meets another test's data. ``agent``
        becomes the default Chat Preset's Agent; the Workspace uses the daemon's work directory."""
        BrowserCase._workspaces += 1
        name = f"journey-{BrowserCase._workspaces}"
        defaults = dict(fields.pop("defaults", None) or {})
        if "default_chat_preset_id" in fields:
            defaults["chat_preset"] = fields.pop("default_chat_preset_id")
        if "default_job_preset_id" in fields:
            defaults["job_preset"] = fields.pop("default_job_preset_id")
        if "default_workflow_name" in fields:
            defaults["workflow"] = fields.pop("default_workflow_name")
        for old_key, role in (
            ("chat_agent", "chat_preset"),
            ("job_agent", "job_preset"),
        ):
            if old_key in defaults:
                agent_name = defaults.pop(old_key)
                defaults[role] = self.ensure_preset(agent_name) if agent_name is not None else None
        for old_key, role in (
            ("default_chat_agent_name", "chat_preset"),
            ("default_job_agent_name", "job_preset"),
        ):
            if old_key in fields:
                agent_name = fields.pop(old_key)
                defaults[role] = self.ensure_preset(agent_name) if agent_name is not None else None
        for deprecated_key in ("default_summary_agent_name", "default_review_agent_name"):
            fields.pop(deprecated_key, None)
        if agent:
            defaults["chat_preset"] = self.ensure_preset(agent)
        body = {"name": name, "display_name": name.upper(), "work_directory": str(self.app.work_directory), **fields}
        self.app.post("/workspaces", body)
        queue_patch = {}
        if defaults.get("job_preset") is not None:
            queue_patch["preset_id"] = defaults["job_preset"]
        if defaults.get("workflow") is not None:
            queue_patch["workflow_name"] = defaults["workflow"]
        if queue_patch:
            self.app.patch(f"/workspaces/{name}/queues/1", queue_patch)
        return name
