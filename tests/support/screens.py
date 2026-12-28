"""Screen Helpers (Page Objects) encapsulating stable locators and workflows for browser scenarios."""

from __future__ import annotations

from playwright.sync_api import Locator, Page


class SignInScreen:
    """The token sign-in screen."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def root(self) -> Locator:
        return self.page.get_by_test_id("sign-in-page")

    @property
    def card(self) -> Locator:
        return self.page.get_by_test_id("sign-in-card")

    @property
    def token_input(self) -> Locator:
        return self.page.get_by_test_id("sign-in-token")

    @property
    def submit_button(self) -> Locator:
        return self.page.get_by_test_id("sign-in-submit")

    @property
    def error_banner(self) -> Locator:
        return self.page.get_by_test_id("sign-in-error")

    def wait_ready(self) -> None:
        self.submit_button.wait_for()

    def sign_in(self, token: str) -> None:
        self.token_input.fill(token)
        self.submit_button.click()


class ShellScreen:
    """Top-level three-panel application shell and navigation actions."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def root(self) -> Locator:
        return self.page.get_by_test_id("app-shell")

    @property
    def left_panel(self) -> Locator:
        return self.page.get_by_test_id("left-panel")

    @property
    def center_panel(self) -> Locator:
        return self.page.get_by_test_id("center-panel")

    @property
    def right_panel(self) -> Locator:
        return self.page.get_by_test_id("right-panel")

    @property
    def view(self) -> Locator:
        return self.page.get_by_test_id("view")

    @property
    def left_header(self) -> Locator:
        return self.left_panel.locator("> header")

    @property
    def left_body(self) -> Locator:
        return self.left_panel.get_by_test_id("left-panel-body")

    @property
    def left_grip(self) -> Locator:
        return self.left_panel.get_by_role("separator")

    @property
    def center_header(self) -> Locator:
        return self.center_panel.locator("> header")

    @property
    def right_header(self) -> Locator:
        return self.right_panel.locator("> header")

    @property
    def right_grip(self) -> Locator:
        return self.right_panel.get_by_role("separator")

    @property
    def nav_groups(self) -> Locator:
        return self.left_panel.get_by_test_id("nav-group")

    def nav_group(self, title: str) -> Locator:
        return self.nav_groups.filter(has=self.page.get_by_role("button", name=title, exact=True))

    @property
    def nav_items(self) -> Locator:
        return self.left_panel.get_by_role("listitem")

    @property
    def queues_nav(self) -> Locator:
        return self.left_panel.get_by_test_id("nav-queues")

    @property
    def breadcrumb(self) -> Locator:
        return self.center_panel.get_by_test_id("breadcrumb")

    def breadcrumb_text(self) -> str:
        return " ".join(self.breadcrumb.inner_text().split())

    @property
    def popup_notices(self) -> Locator:
        return self.page.get_by_test_id("popup-notices")

    def open_settings_menu(self) -> None:
        self.page.get_by_role("button", name="Settings", exact=True).click()

    def switch_workspace(self, title: str) -> None:
        self.open_settings_menu()
        self.page.get_by_role("menuitem", name="Workspace", exact=True).click()
        self.page.get_by_role("menuitem", name=title).click()

    def sign_out(self) -> None:
        self.open_settings_menu()
        self.page.get_by_role("menuitem", name="Sign out", exact=True).click()


class AgentFormScreen:
    """The unified single-page Agent Tool creation/edit form."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def panel(self) -> Locator:
        return self.page.get_by_test_id("agent-tool-form")

    @property
    def display_name_input(self) -> Locator:
        return self.panel.get_by_test_id("agent-display-name")

    @property
    def name_input(self) -> Locator:
        return self.panel.get_by_test_id("agent-name")

    @property
    def type_select(self) -> Locator:
        return self.panel.get_by_test_id("agent-type")

    @property
    def command_input(self) -> Locator:
        return self.panel.get_by_test_id("agent-command")

    @property
    def options_input(self) -> Locator:
        return self.panel.get_by_test_id("agent-options")

    @property
    def tabs(self) -> Locator:
        return self.panel.get_by_role("tablist").get_by_role("tab")

    @property
    def probe_tested(self) -> Locator:
        return self.panel.get_by_test_id("agent-probe-tested")

    @property
    def config_rows(self) -> Locator:
        return self.panel.get_by_test_id("agent-config-row")

    def add_config(self, name: str, settings: str) -> None:
        """Add a config through its dialog."""
        self.panel.get_by_test_id("config-add").click()
        self.page.get_by_test_id("config-name").fill(name)
        self.page.get_by_test_id("config-settings").fill(settings)
        self.page.get_by_test_id("config-save").click()

    @property
    def probe_button(self) -> Locator:
        return self.panel.get_by_test_id("agent-probe-button")

    @property
    def probe_result(self) -> Locator:
        return self.panel.get_by_test_id("agent-probe-result")

    @property
    def preview(self) -> Locator:
        return self.panel.get_by_test_id("command-preview")

    @property
    def submit_button(self) -> Locator:
        return self.panel.get_by_test_id("agent-submit")

    def field_error(self, field_name: str) -> Locator:
        return self.panel.locator(f'[data-field="{field_name}"]').get_by_test_id("field-error")

    def select_type(self, kind: str) -> None:
        self.type_select.select_option(kind)
        expected = "interactive Agent CLI over ACP" if kind == "acp" else "one-shot command per turn"
        self.panel.get_by_test_id("agent-type-intro").filter(has_text=expected).wait_for()

    def fill(
        self,
        *,
        display_name: str | None = None,
        name: str | None = None,
        command: str | None = None,
        options: str | None = None,
    ) -> None:
        if display_name is not None:
            self.display_name_input.fill(display_name)
        if name is not None:
            self.name_input.fill(name)
        if command is not None:
            self.command_input.fill(command)
        if options is not None:
            self.options_input.fill(options)

    def test_connection(self) -> None:
        self.probe_button.click()

    def submit(self) -> None:
        self.submit_button.click()


class JobDetailScreen:
    """The unified full-page Job Detail view (Task, Chat, Workflow log)."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def root(self) -> Locator:
        return self.page.get_by_role("region", name="Job details")

    @property
    def column(self) -> Locator:
        return self.root.get_by_test_id("job-detail-column")

    @property
    def back_button(self) -> Locator:
        return self.root.get_by_role("button", name="Back", exact=True)

    @property
    def tabs_bar(self) -> Locator:
        return self.root.get_by_test_id("job-detail-bar")

    @property
    def collapse_tabs_button(self) -> Locator:
        return self.root.get_by_role("button", name="Collapse tabs", exact=True)

    @property
    def expand_tabs_button(self) -> Locator:
        return self.root.get_by_role("button", name="Expand tabs", exact=True)

    @property
    def status(self) -> Locator:
        return self.root.get_by_test_id("job-status")

    @property
    def tabs(self) -> Locator:
        return self.root.get_by_role("tablist", name="Job sections").get_by_role("tab")

    def tab(self, name: str) -> Locator:
        return self.root.get_by_role("tab", name=name, exact=True)

    def open_tab(self, name: str) -> None:
        if self.expand_tabs_button.is_visible():
            self.expand_tabs_button.click()
        self.tab(name).click()

    @property
    def task_panel(self) -> Locator:
        return self.root.get_by_role("tabpanel", name="Task")

    @property
    def chat_panel(self) -> Locator:
        return self.root.get_by_role("tabpanel", name="Chat")

    @property
    def log_panel(self) -> Locator:
        return self.root.get_by_role("tabpanel", name="Workflow log")

    @property
    def task_title(self) -> Locator:
        return self.task_panel.get_by_test_id("doc-card-title")

    @property
    def task_footer(self) -> Locator:
        return self.task_panel.get_by_test_id("doc-card-foot")

    @property
    def task_markdown(self) -> Locator:
        return self.task_panel.get_by_test_id("doc-card-markdown")

    @property
    def task_editor(self) -> Locator:
        return self.task_panel.get_by_label("Task content (read-only)", exact=True)

    @property
    def log(self) -> Locator:
        return self.root.get_by_test_id("job-log")

    @property
    def log_meta(self) -> Locator:
        return self.root.get_by_test_id("workflow-log-meta")

    def go_back(self) -> None:
        self.back_button.click()


class QueueScreen:
    """The Queue management screen: lanes, Job rows, footer status, and start/stop actions."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def lanes_region(self) -> Locator:
        return self.page.get_by_role("region", name="Queue jobs")

    @property
    def lane_cards(self) -> Locator:
        return self.lanes_region.get_by_test_id("queue-lane-card")

    def job_row(self, number: int, *, lane: str | None = None) -> Locator:
        if lane is not None:
            return self.page.locator(f'[data-job="{number}"][data-lane="{lane}"]')
        return self.page.locator(f'[data-job="{number}"]')

    @property
    def footer(self) -> Locator:
        return self.page.get_by_test_id("queue-footer")

    @property
    def status(self) -> Locator:
        return self.footer.get_by_test_id("queue-status")

    @property
    def preset_button(self) -> Locator:
        return self.footer.get_by_role("button", name="Queue Preset", exact=True)

    @property
    def workflow_button(self) -> Locator:
        return self.footer.get_by_role("button", name="Queue Workflow", exact=True)

    @property
    def start_button(self) -> Locator:
        return self.footer.get_by_role("button", name="Start", exact=True)

    @property
    def stop_button(self) -> Locator:
        return self.footer.get_by_role("button", name="Stop", exact=True)

    def start(self) -> None:
        self.start_button.click()

    def stop(self) -> None:
        self.stop_button.click()

    def open_job_chat(self, number: int) -> None:
        self.job_row(number).get_by_role("button", name=f"Open Job #{number} Chat").click()


class ChatScreen:
    """Chat conversation stage: thread, scroller, composer, message wraps, and Agent request cards.

    Accepts either a `Page` or a scoped parent `Locator` so the same helper works on standalone
    Chat screens and embedded Job/Run conversations.
    """

    def __init__(self, root: Page | Locator) -> None:
        self.root = root

    @property
    def conversation(self) -> Locator:
        return self.root.get_by_label("Conversation")

    @property
    def thread(self) -> Locator:
        return self.root.get_by_test_id("chat-thread")

    @property
    def scroller(self) -> Locator:
        return self.root.get_by_test_id("chat-scroll")

    @property
    def dock(self) -> Locator:
        return self.root.get_by_test_id("chat-dock")

    @property
    def composer_wrap(self) -> Locator:
        return self.root.get_by_test_id("composer-wrap")

    @property
    def composer(self) -> Locator:
        return self.root.get_by_test_id("composer")

    @property
    def composer_toolbar(self) -> Locator:
        return self.root.get_by_test_id("composer-toolbar")

    @property
    def composer_toolbar_left(self) -> Locator:
        return self.root.get_by_test_id("composer-toolbar-left")

    @property
    def message_input(self) -> Locator:
        return self.composer.get_by_label("Message to the agent")

    @property
    def messages(self) -> Locator:
        return self.root.get_by_test_id("chat-message")

    @property
    def user_wraps(self) -> Locator:
        return self.root.get_by_test_id("message-wrap-user")

    @property
    def assistant_wraps(self) -> Locator:
        return self.root.get_by_test_id("message-wrap-assistant").or_(self.root.get_by_test_id("turn-response"))

    @property
    def system_wraps(self) -> Locator:
        return self.root.get_by_test_id("message-wrap-system")

    def message_wraps(self, role: str | None = None) -> Locator:
        if role == "user":
            return self.user_wraps
        if role == "assistant":
            return self.assistant_wraps
        if role == "system":
            return self.system_wraps
        return self.user_wraps.or_(self.assistant_wraps).or_(self.system_wraps)

    @property
    def permission_cards(self) -> Locator:
        return self.root.get_by_test_id("permission-card")

    @property
    def question_cards(self) -> Locator:
        return self.root.get_by_test_id("question-card")

    @property
    def permission_popup(self) -> Locator:
        return self.root.get_by_role("alert", name="Agent permission request")

    @property
    def question_popup(self) -> Locator:
        return self.root.get_by_role("group", name="Agent question")

    @property
    def question_logs(self) -> Locator:
        return self.root.get_by_test_id("question-log")

    @property
    def thinking_status(self) -> Locator:
        return self.root.get_by_role("status", name="Thinking…")


class KnowledgeScreen:
    """The Knowledge and Notes list screen: type tabs, search toolbar, cards, and empty note."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def view(self) -> Locator:
        return self.page.get_by_test_id("view")

    @property
    def toolbar(self) -> Locator:
        return self.view.get_by_role("search")

    @property
    def search_input(self) -> Locator:
        return self.page.get_by_label("Search title and content")

    @property
    def tablist(self) -> Locator:
        return self.view.get_by_role("tablist", name="Knowledge types")

    @property
    def tabs(self) -> Locator:
        return self.tablist.get_by_role("tab")

    def tab(self, name: str) -> Locator:
        return self.tablist.get_by_role("tab", name=name, exact=True)

    @property
    def lists(self) -> Locator:
        return self.view.get_by_role("list")

    @property
    def cards(self) -> Locator:
        return self.page.get_by_test_id("knowledge-card")

    @property
    def pinned_cards(self) -> Locator:
        return self.cards.filter(has=self.page.get_by_role("button", name="Unpin", exact=True))

    def card(self, title: str) -> Locator:
        return self.cards.filter(has_text=title)

    @property
    def card_titles(self) -> Locator:
        return self.cards.locator("h3")

    @property
    def empty_note(self) -> Locator:
        return self.page.get_by_test_id("knowledge-empty-note")

    def titles(self) -> list[str]:
        self.lists.first.wait_for(state="attached")
        return self.card_titles.all_inner_texts()

    def open_card(self, title: str) -> KnowledgeModalScreen:
        self.card(title).click()
        return KnowledgeModalScreen(self.page)

    def open_card_menu(self, title: str) -> Locator:
        self.card(title).get_by_role("button", name=f"More actions for {title}", exact=True).click()
        return self.page.get_by_role("menu")


class KnowledgeModalScreen:
    """The Knowledge details modal dialog (preview & edit modes)."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @property
    def dialog(self) -> Locator:
        return self.page.get_by_role("dialog", name="Knowledge details")

    @property
    def header(self) -> Locator:
        return self.dialog.locator("> header")

    @property
    def title_heading(self) -> Locator:
        return self.header.locator("h2")

    @property
    def title_input(self) -> Locator:
        return self.dialog.get_by_label("Knowledge title")

    @property
    def content_input(self) -> Locator:
        return self.dialog.get_by_label("Knowledge content")

    @property
    def body(self) -> Locator:
        return self.dialog.get_by_test_id("editor-modal-body")

    @property
    def content_area(self) -> Locator:
        return self.dialog.get_by_test_id("editor-content-area")

    @property
    def markdown(self) -> Locator:
        return self.dialog.get_by_test_id("markdown-body")

    @property
    def footer(self) -> Locator:
        return self.dialog.locator("> footer")

    @property
    def footer_tools(self) -> Locator:
        return self.dialog.get_by_test_id("editor-footer-tools")

    @property
    def footer_actions(self) -> Locator:
        return self.dialog.get_by_test_id("editor-footer-actions")

    @property
    def edited_at(self) -> Locator:
        return self.dialog.get_by_test_id("editor-edited-at")

    @property
    def preview_button(self) -> Locator:
        return self.footer_tools.get_by_role("button", name="Preview", exact=True)

    @property
    def edit_button(self) -> Locator:
        return self.footer_tools.get_by_role("button", name="Edit", exact=True)

    @property
    def copy_button(self) -> Locator:
        return self.footer_tools.get_by_role("button", name="Copy", exact=True)

    @property
    def close_button(self) -> Locator:
        return self.footer_actions.get_by_role("button", name="Close", exact=True)

    @property
    def save_button(self) -> Locator:
        return self.footer_actions.get_by_role("button", name="Save", exact=True)

    @property
    def cancel_button(self) -> Locator:
        return self.footer_actions.get_by_role("button", name="Cancel", exact=True)
