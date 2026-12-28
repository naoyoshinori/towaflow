import { attempt, isAbort } from "../../core/api.js";
import { getTask, updateTask } from "../../core/api-client.js";
import { navigate } from "../../core/router.js";
import { watchNow } from "../../core/events.js";
import { STAGES, label, taskFingerprint } from "../../core/common.js";
import { agoSpan, confirmDialog, h, icon, newButton, statusPill, toast } from "../../ui/dom.js";
import { createListView } from "../../ui/list-view.js";
import { renderListPage } from "../../ui/page-layout.js";
import { setRight } from "../../shell/right-panel.js";
import { createTaskDetailPanel, useTaskModal } from "./task-detail-panel.js";
import { openTaskModal } from "./task-modal.js";
import { shell } from "../../shell/shell.js";
import { backgroundAutomation, can, currentWorkspace, workspacePath, workspaceUrl } from "../../core/state.js";
import { loadPresets } from "../../core/presets.js";
import { addToQueue, isTaskInQueue, loadWorkspaceQueues, taskMoreMenu } from "./task-menu.js";
import { loadTaskOptions } from "./task-form.js";

const listState = {};  // the list's page, sort, search and filters: kept while the screen is reopened to show another Task

export async function tasksView(selectedId) {
  const view = shell("tasks");
  const base = workspacePath(currentWorkspace);
  let shown = "";
  let presetsCache = [];
  let queuesCache = [];
  let taskPanel = null;  // the detail panel of the open Task, once it is made (below)
  const rowMenu = (task) => taskMoreMenu(task, {
    ariaLabel: `More actions for Task #${task.number}`,
    presets: presetsCache,
    queues: queuesCache,
    onChanged: () => { shown = ""; list.load(); },
    onDeleted: () => {
      if (String(selectedId) === String(task.number)) navigate(workspaceUrl("tasks"));
    },
  });
  const list = createListView({
    label: "Tasks", path: () => `${base}/tasks`, state: listState, defaultSort: "updated_at", defaultOrder: "desc",
    searchPlaceholder: "Search tasks", empty: "No tasks here yet. Use New task, or plan one in a chat.", emptyFound: "No task matches.",
    fixed: () => ({ archive: "active" }),
    prepare: async () => {
      const [loadedPresets, loadedQueues] = await Promise.all([
        loadPresets({ fresh: true }),
        loadWorkspaceQueues(currentWorkspace),
      ]);
      presetsCache = loadedPresets;
      queuesCache = loadedQueues;
    },
    filters: [
      { key: "status", kind: "multi", label: "Filter by status", param: "status", options: STAGES.map((s) => [s, label(s)]) },
    ],
    actions: can("user") ? [newButton(() => { if (useTaskModal()) openTaskModal(null, { workspace: currentWorkspace, edit: true, onChanged: () => { shown = ""; list.load(); } }); else navigate(workspaceUrl("tasks", "new")); })] : [],
    rowKey: (t) => t.number, isSelected: (t) => String(t.number) === String(selectedId),
    onPick: async (t) => {
      if (useTaskModal()) {
        openTaskModal(t, { onChanged: () => { shown = ""; list.load(); } });
        return;
      }
      if (String(t.number) !== String(selectedId) && taskPanel?.isDirty()) {
        if (!(await taskPanel.saveIfDirty())) return;
      }
      navigate(workspaceUrl("tasks", t.number));
    },
    columns: [
      { key: "pin", title: "Pin", width: "2.25rem", icon: true, stop: true, cell: (t) => h("button", {
        type: "button",
        class: "iconbtn small pin-toggle" + (t.pinned_at ? " pin-on" : ""),
        title: t.pinned_at ? "Unpin" : "Pin",
        "aria-label": t.pinned_at ? "Unpin" : "Pin",
        "aria-pressed": String(Boolean(t.pinned_at)),
        disabled: !can("user", t.workspace_name) || t.archived,
        onclick: async () => {
          if (await attempt(() => updateTask(t, { pinned: !t.pinned_at }))) { shown = ""; list.load(); }
        },
      }, icon("pin")) },
      { key: "number", title: "#", width: "4rem", sort: "number", firstOrder: "desc", cls: "soft", cell: (t) => `#${t.number}` },
      { key: "title", title: "Title", sort: "title", pick: true, cell: (t) => h("span", { class: "title-text" }, t.title) },
      { key: "status", title: "Status", width: "8.5rem", sort: "status", pick: true, cell: (t) => [h("span", { class: `dot s-${t.status} narrow-only`, "data-testid": "status-dot", "aria-hidden": "true" }), h("span", { class: "narrow-hide", "data-testid": "status-pill-wrap" }, [statusPill(t.status), t.archived ? " · Archived" : ""]), h("span", { class: "sr-only" }, label(t.status))] },
      { key: "updated_at", title: "Updated", width: "8rem", sort: "updated_at", firstOrder: "desc", narrow: false, pick: true, cls: "soft", cell: (t) => agoSpan(t.updated_at) },
      { key: "actions", title: "Actions", width: "4.75rem", icon: true, stop: true, cell: (t) => {
        const inQueue = isTaskInQueue(t);
        const queueTitle = inQueue && t.latest_job?.queue_name ? `Already in ${t.latest_job.queue_name}` : "Add to Queue";
        return h("span", { class: "row-actions" },
          backgroundAutomation() ? h("button", {
            type: "button",
            class: "iconbtn small",
            title: queueTitle,
            "aria-label": "Add to Queue",
            disabled: t.archived || !can("user", t.workspace_name) || inQueue,
            onclick: async (e) => {
              await addToQueue(t, { anchor: /** @type {HTMLElement} */ (e.currentTarget), queues: queuesCache, done: () => { shown = ""; list.load(); } });
            },
          }, icon("enter")) : null,
          rowMenu(t));
      } },
    ],
  });
  renderListPage(view, { title: "Tasks", content: list.el, className: "tasklist", ariaLabel: "Tasks" });
  const modalMode = selectedId && useTaskModal();
  setRight({ ariaLabel: "Task details", open: !!selectedId && !modalMode, crumb: false });

  watchNow({ workspace: currentWorkspace, areas: ["tasks", "chats", "jobs", "queues"] }, () => list.load());

  if (!selectedId) return;

  if (modalMode) {
    if (selectedId === "new") {
      openTaskModal(null, { workspace: currentWorkspace, edit: true, onChanged: () => { shown = ""; list.load(); } });
      return;
    }
    try {
      const task = await getTask(currentWorkspace, selectedId);
      if (!view.isConnected) return;
      openTaskModal(task, { onChanged: () => { shown = ""; list.load(); } });
    } catch (error) {
      if (!isAbort(error) && view.isConnected) {
        if (error.status === 404) { toast(`Task #${selectedId} was not found.`, true); navigate(workspaceUrl("tasks")); }
        else toast(error.message || "The Task could not be loaded.", true);
      }
    }
    return;
  }

  let definitions = null;
  taskPanel = createTaskDetailPanel({
    onChanged: () => { shown = ""; list.load(); },
    onBack: () => {
      const leave = () => { navigate(workspaceUrl("tasks")); };
      if (selectedId === "new" && taskPanel.isDirty()) confirmDialog("Discard unsaved changes?", leave, { ok: "Discard", tone: "danger" }); else leave();
    },
    backLabel: "Back to the task list",
    onCreated: (task) => { list.load(); navigate(workspaceUrl("tasks", task.number)); },
  });

  if (selectedId === "new") {
    definitions = await loadTaskOptions();
    if (!view.isConnected) return;
    taskPanel.renderNew(currentWorkspace);
    return;
  }

  let failed = false;  // a failed read is said once, not at every refresh
  watchNow({ workspace: currentWorkspace, areas: ["tasks", "jobs"] }, async () => {
    if (taskPanel.isEditing()) return;
    let task;
    try { task = await getTask(currentWorkspace, selectedId); }
    catch (error) {
      if (isAbort(error) || !view.isConnected) return;
      if (error.status === 404) { toast(`Task #${selectedId} was not found.`, true); navigate(workspaceUrl("tasks")); }
      else if (!failed) toast(error.message || "The Task could not be loaded.", true);
      failed = true;
      return;
    }
    failed = false;
    if (!definitions) {
      definitions = await loadTaskOptions();
    }
    if (!view.isConnected) return;
    const key = `${taskFingerprint(task)}|${definitions.agents.length}:${definitions.workflows.length}:${definitions.presets.length}:${definitions.instructions.length}`;
    if (key === shown) return;
    shown = key;
    taskPanel.render(task);
  });
}
