import { when } from "../../core/format.js";
import { isAbort, registerStopper } from "../../core/api.js";
import { cancelJob, getJob, getQueue, postJobMessage } from "../../core/api-client.js";
import { JOB_FINISHED, jobFingerprint } from "../../core/common.js";
import { watchNow } from "../../core/events.js";
import { historyJobRoute, navigate, queueJobRoute, registerTabSwitcher, replaceRoute } from "../../core/router.js";
import { can, currentWorkspace, inWorkspace } from "../../core/state.js";
import { setRight } from "../../shell/right-panel.js";
import { setCrumb, shell } from "../../shell/shell.js";
import { copyIconButton, h, icon, statusPill } from "../../ui/dom.js";
import { createDocCard } from "../../ui/doc-card.js";
import { loadPresets } from "../../core/presets.js";
import { mountConversation } from "../chat/chat.js";
import { jobToolConfigText } from "../chat/chat-composer.js";
import { assistantActions, messageBubble } from "../chat/conversation.js";
import { jobLabel, jobTaskStatusBar, workflowLog } from "./job-details.js";

/**
 * Unified full-page Job Detail screen shared by Queue (`#/w/<ws>/queue/<q>/job/<j>/<tab>`)
 * and Run History (`#/w/<ws>/history/<j>/<tab>`).
 *
 * Caller differences are limited to route context (`source`, `returnRoute`, `defaultTab`),
 * sidebar selection, breadcrumb, and back link. Job capabilities (follow-up chat, Stop,
 * question/permission replies) are decided strictly from the Job's state and user permissions.
 *
 * @param {import("../../core/router.js").JobDetailRoute} ctx
 */
export async function jobDetailView(ctx) {
  const isQueue = ctx.source === "queue";
  const targetJob = Number(ctx.jobNumber);
  const queueNumber = isQueue ? Number(ctx.queueNumber) : null;
  const view = shell(isQueue ? `queue:${ctx.queueNumber}` : "history");
  setRight({ ariaLabel: "Job details", open: false, crumb: false });

  const mayWork = can("user");
  const watchAreas = isQueue ? ["jobs", "queues"] : ["jobs"];

  /** @type {import("../../core/api-client.js").QueueResponse | null} */
  let queue = null;
  /** @type {import("../../core/api-client.js").JobResponse | null} */
  let job = null;
  /** @type {import("../../core/api-client.js").PresetResponse[]} */
  let presets = [];
  let instRows = [];
  let activeTab = ctx.tab;
  let taskFingerprint = null;
  let chatMounted = null;
  let logWrap = null;
  let logMounted = false;
  let destroyed = false;

  const isJobFinished = () => Boolean(job && JOB_FINISHED.includes(job.state));
  const isVerifying = () => job?.state === "verifying";
  const hasWorkflow = () => Boolean(job?.workflow);

  const tabHash = (tab) => (
    isQueue && ctx.queueNumber !== null
      ? queueJobRoute(currentWorkspace, ctx.queueNumber, targetJob, tab)
      : historyJobRoute(currentWorkspace, targetJob, tab)
  );

  // Back button (matching Agents -> Presets), centered 48rem tab bar, and persistent Task doc-card
  const backBtn = h("button", {
    type: "button",
    class: "btn flat small back-btn",
    onclick: () => navigate(ctx.returnRoute),
  }, icon("back"), "Back");
  const statusSlot = h("div", { class: "job-detail-status", "data-testid": "job-status" });

  const tabButtons = {};
  const makeTab = (id, text) => {
    const btn = h("button", {
      type: "button",
      role: "tab",
      id: `tab-${id}`,
      "aria-controls": `panel-${id}`,
      "aria-selected": String(activeTab === id),
      onclick: () => {
        if (activeTab === id) return;
        selectTab(id);
        replaceRoute(tabHash(id));
      },
    }, text);
    tabButtons[id] = btn;
    return btn;
  };
  const logTabBtn = makeTab("log", "Workflow log");
  logTabBtn.hidden = activeTab !== "log";
  const tabsBar = h(
    "div",
    { class: "tabs job-detail-tabs", role: "tablist", "aria-label": "Job sections" },
    makeTab("task", "Task"),
    makeTab("chat", "Chat"),
    logTabBtn,
  );

  const copyBtn = copyIconButton("Copy task content", () => job?.task_content || "", { class: "small doc-card-action" });
  const taskCard = createDocCard({
    icon: "tasks",
    title: "",
    content: "",
    readOnly: true,
    mayWrite: false,
    textareaLabel: "Task content (read-only)",
    emptyMessage: "No task content.",
    emptyActionLabel: "",
    extraActions: () => [copyBtn],
    onSave: () => {},
  });
  taskCard.paint();

  const taskPane = h("div", { id: "panel-task", role: "tabpanel", "aria-labelledby": "tab-task", class: "job-detail-pane job-detail-task" }, taskCard.el);
  const chatPane = h("div", { id: "panel-chat", role: "tabpanel", "aria-labelledby": "tab-chat", class: "job-detail-pane job-detail-chat" });
  const logPane = h("div", { id: "panel-log", role: "tabpanel", "aria-labelledby": "tab-log", class: "job-detail-pane job-detail-log" });
  const panes = { task: taskPane, chat: chatPane, log: logPane };

  let tabsCollapsed = isQueue && activeTab === "chat";
  const collapseBtn = h("button", {
    type: "button",
    class: "iconbtn small job-detail-tabs-toggle",
    "aria-label": "Collapse tabs",
    title: "Collapse tabs",
    "aria-expanded": "true",
    "aria-controls": "job-detail-bar",
  }, icon("chevron"));
  const expandBtn = h("button", {
    type: "button",
    class: "iconbtn small job-detail-tabs-expand",
    "aria-label": "Expand tabs",
    title: "Expand tabs",
    "aria-expanded": "false",
    "aria-controls": "job-detail-bar",
  }, icon("chevron"));
  const expandRow = h(
    "div",
    { class: "job-detail-expand-row" },
    h("div", { class: "job-detail-expand-inner" }, expandBtn),
  );

  const bar = h(
    "div",
    { id: "job-detail-bar", class: "job-detail-bar", "data-testid": "job-detail-bar" },
    tabsBar,
    statusSlot,
    collapseBtn,
  );
  const root = h(
    "section",
    { class: "job-detail page-form-shell", "aria-label": "Job details" },
    h("div", { class: "page-back-row" }, backBtn),
    expandRow,
    h("div", { class: "job-detail-col", "data-testid": "job-detail-column" }, bar, h("div", { class: "job-detail-body" }, taskPane, chatPane, logPane)),
  );
  const syncTabsVisibility = ({ focus = false } = {}) => {
    bar.hidden = tabsCollapsed;
    expandRow.hidden = !tabsCollapsed;
    root.classList.toggle("is-tabs-collapsed", tabsCollapsed);
    if (focus) {
      (tabsCollapsed ? expandBtn : collapseBtn).focus();
    }
    if (activeTab === "chat") {
      requestAnimationFrame(() => chatMounted?.stage?.scrollBottom?.update());
    }
  };
  collapseBtn.onclick = () => {
    tabsCollapsed = true;
    syncTabsVisibility({ focus: true });
  };
  expandBtn.onclick = () => {
    tabsCollapsed = false;
    syncTabsVisibility({ focus: true });
  };
  view.replaceChildren(root);

  const paintHead = () => {
    if (destroyed || !view.isConnected) return;
    const labelText = jobLabel({ number: job?.number ?? targetJob });
    const titleText = (job?.task_title || "").trim();
    const crumbLabel = titleText ? `${labelText} · ${titleText}` : labelText;
    const crumbLeaf = h("span", { class: "job-detail-crumb", title: crumbLabel }, crumbLabel);
    if (isQueue) {
      const qName = queue?.name || `Queue #${ctx.queueNumber}`;
      setCrumb([
        "Queues",
        h("a", { class: "crumb-link", href: ctx.returnRoute }, qName),
        crumbLeaf,
      ]);
    } else {
      setCrumb([
        h("a", { class: "crumb-link", href: ctx.returnRoute }, "Run History"),
        crumbLeaf,
      ]);
    }
    if (job) {
      const pill = statusPill(job.state);
      if (job.finished_at) { const exact = when(job.finished_at); if (exact !== "—") pill.title = exact; }
      statusSlot.replaceChildren(pill);
    }
  };

  const paintTask = () => {
    if (!job || destroyed) return;
    const fp = jobFingerprint(job);
    if (fp === taskFingerprint) return;
    taskFingerprint = fp;
    const title = (job.task_title || "").trim() || "(Untitled)";
    taskCard.setTitle(title, title);
    taskCard.setContent(job.task_content || "");
    const { left, right } = jobTaskStatusBar(job);
    taskCard.setStatus(left, right);
  };

  const syncLogTab = () => {
    if (!job || destroyed) return;
    const visible = hasWorkflow();
    tabButtons.log.hidden = !visible;
    if (!visible) {
      if (logWrap) {
        /** @type {any} */ (logWrap).stop?.();
        logWrap = null;
        logMounted = false;
        logPane.replaceChildren();
      }
      if (activeTab === "log") {
        selectTab(ctx.defaultTab);
        replaceRoute(tabHash(ctx.defaultTab));
      }
      return;
    }
    if (logWrap) {
      /** @type {any} */ (logWrap).sync?.(job);
    } else if (activeTab === "log" && !logMounted) {
      ensureLogMounted();
    }
  };

  const applyJob = (found) => {
    if (!found || destroyed) return;
    job = found;
    paintHead();
    paintTask();
    syncLogTab();
    chatMounted?.updateControls();
  };

  const readJobMeta = async () => {
    try {
      if (isQueue && queueNumber !== null) {
        const [q, j] = await Promise.all([
          getQueue(currentWorkspace, queueNumber),
          getJob(currentWorkspace, targetJob),
        ]);
        queue = q;
        return j;
      }
      const j = await getJob(currentWorkspace, targetJob);
      if (j && !j.preset && j.queue_number != null && !queue) {
        queue = await getQueue(currentWorkspace, j.queue_number).catch(() => null);
      }
      return j;
    } catch (error) {
      if (!isAbort(error) && !destroyed && view.isConnected) navigate(ctx.returnRoute);
      throw error;
    }
  };

  const paintControls = (box, perms, inp) => {
    const closed = !mayWork || inp.disabled;
    box.setLabels({ toolConfig: jobToolConfigText(job, queue, presets) });
    box.setInstructions({
      visible: !perms.question(),
      disabled: closed,
      onChange: (rows) => { instRows = rows; },
    });
    box.setControlState({
      attach: { visible: true, disabled: closed },
      preset: { visible: false, disabled: true },
      toolConfig: { visible: true, disabled: true },
    });
  };

  const jobPlaceholder = (conv) => {
    if (!mayWork) return "This credential can only read.";
    if (conv.pending > 0) return "Waiting for your decision…";
    if (isVerifying()) return "Workflow is verifying…";
    if (job?.state === "queued") return "Job is queued…";
    if (job?.state === "on_hold") return "Job is on hold…";
    if (job?.state === "running" || job?.state === "user_input_required") return "Job is running…";
    if (!job) return "Loading…";
    return "Describe what you want done.";
  };

  const ensureChatMounted = () => {
    if (chatMounted || destroyed) return;
    chatMounted = mountConversation({
      view: chatPane,
      path: inWorkspace(currentWorkspace, "jobs", targetJob),
      bubble: (m, opts) => messageBubble(m, opts).wrap,
      turnActions: (text) => assistantActions(text),
      beforeRead: readJobMeta,
      watch: { workspace: currentWorkspace, areas: watchAreas },
      mayWork,
      isStopActive: (conv) => conv.waiting || isVerifying(),
      canSubmit: isJobFinished,
      composerBase: ({ conv, stopping, sendLock, input }) => {
        const stopMode = mayWork && (conv.waiting || isVerifying());
        const finished = isJobFinished();
        return {
          mode: stopMode ? "stop" : "send",
          disabled: !mayWork || conv.pending > 0 || !finished,
          placeholder: jobPlaceholder(conv),
          sendDisabled: stopMode
            ? stopping
            : (!mayWork || conv.pending > 0 || !finished || conv.waiting || sendLock.busy || !input.value.trim()),
        };
      },
      sendMessage: (body) => postJobMessage(currentWorkspace, targetJob, body),
      cancelRun: () => cancelJob(currentWorkspace, targetJob),
      getInstructionRows: () => instRows,
      onMeta: (found) => {
        if (found) applyJob(found);
      },
      onDecided: () => chatMounted?.conv.reload(),
      onAfterSend: (box, perms, inp) => {
        instRows = [];
        box.setInstructions({
          visible: !perms.question(),
          rows: [],
          disabled: !mayWork || inp.disabled,
          onChange: (rows) => { instRows = rows; },
          resetExpanded: true,
        });
      },
      onAfterCancel: (updated) => {
        if (job) applyJob({ ...job, ...updated });
      },
      paintControls,
    });
    chatMounted.updateControls();
    chatMounted.startWatch();
  };

  const ensureLogMounted = () => {
    if (logMounted || !job || !hasWorkflow() || destroyed) return;
    logMounted = true;
    logWrap = workflowLog(job, { getJob: () => job, scrollContainer: logPane });
    logPane.replaceChildren(h("div", { class: "field workflow-log-pane", "data-field": "log" }, logWrap));
  };

  const selectTab = (tab) => {
    if (destroyed) return;
    if (tab === "log" && job && !hasWorkflow()) {
      tab = ctx.defaultTab;
      replaceRoute(tabHash(tab));
    }
    activeTab = tab;
    for (const [id, btn] of Object.entries(tabButtons)) {
      btn.setAttribute("aria-selected", String(id === tab));
    }
    for (const [id, pane] of Object.entries(panes)) {
      pane.hidden = id !== tab;
    }
    if (tab === "chat") {
      ensureChatMounted();
      requestAnimationFrame(() => chatMounted?.stage?.scrollBottom?.update());
    } else if (tab === "log") {
      ensureLogMounted();
    }
  };

  const unregisterTabSwitcher = registerTabSwitcher(ctx.key, selectTab);
  const destroy = () => {
    if (destroyed) return;
    destroyed = true;
    unregisterTabSwitcher();
    if (logWrap) {
      /** @type {any} */ (logWrap).stop?.();
      logWrap = null;
    }
  };
  registerStopper(destroy);

  paintHead();
  syncTabsVisibility();
  selectTab(activeTab);

  loadPresets().then((found) => {
    presets = found || [];
    chatMounted?.updateControls();
  }).catch(() => {});

  const refreshMeta = async () => {
    if (destroyed || !view.isConnected) return;
    try {
      const found = await readJobMeta();
      if (found) applyJob(found);
    } catch (_) {
      /* handled in readJobMeta */
    }
  };

  // Watch Job/Queue updates so header, Details, and deletion redirects stay live even before Chat is opened.
  watchNow({ workspace: currentWorkspace, areas: watchAreas }, refreshMeta);
}
