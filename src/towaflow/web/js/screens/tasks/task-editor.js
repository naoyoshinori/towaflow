import { attempt } from "../../core/api.js";
import { createTask, updateTask } from "../../core/api-client.js";
import { taskLabel } from "../../core/common.js";
import { h, toast } from "../../ui/dom.js";
import {
  autoSizeTextarea,
  createEditorFields,
  createEditorFooter,
  createEditorHistory,
  createPinButton,
  createTaskIdBar,
  createTaskStatusBar,
} from "../../ui/editor-surface.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { can, currentWorkspace } from "../../core/state.js";
import { taskMoreMenu } from "./task-menu.js";

// Shared Task editor controller used by both the Task modal (task-modal.js) and the Task detail right panel
// (task-detail-panel.js). Manages draft fields, undo/redo history, status bar, pin toggle, footer, and save/create.

function setCaretStart(el) {
  try { el.setSelectionRange(0, 0); } catch (_) { /* non-selectable */ }
}

/**
 * @param {{
 *   onRender: (parts: {
 *     task: any,
 *     editing: boolean,
 *     mode: "view" | "edit" | "create",
 *     idLabel: string,
 *     titleControl: HTMLElement | null,
 *     shownTitle: string,
 *     pinButton: HTMLElement | null,
 *     bodyNodes: HTMLElement[],
 *     footer: HTMLElement,
 *   }) => void,
 *   getScrollContainer?: () => Element | null,
 *   onChanged?: (task?: any) => void,
 *   onSaved?: (task?: any) => void,
 *   onCreated?: (task?: any) => void,
 *   onDeleted?: () => void,
 *   onNavigate?: () => void,
 *   onCancel?: () => void,
 *   onAction?: () => void,
 *   onPinToggled?: (updated: any) => void,
 *   menuOnChanged?: (updated?: any) => void,
 *   actionTextFor?: (task: any) => string,
 *   actionClassFor?: (task: any) => string,
 *   cancelOnNew?: boolean,
 *   getPresets?: () => any[],
 *   getQueues?: () => any[],
 *   getChat?: () => any,
 * }} opts
 */
export function createTaskEditor(opts) {
  const {
    onRender,
    getScrollContainer,
    onChanged = () => {},
    onSaved = () => {},
    onCreated = () => {},
    onDeleted = () => {},
    onNavigate,
    onCancel,
    onAction,
    onPinToggled,
    menuOnChanged,
    actionTextFor = () => "Save",
    actionClassFor = () => "btn primary",
    cancelOnNew = true,
    getPresets = () => [],
    getQueues = () => [],
    getChat = () => undefined,
  } = opts;

  /** @type {any} */
  let task = null;
  /** @type {string | null} */
  let workspaceName = currentWorkspace;
  /** @type {"view" | "edit" | "create"} */
  let mode = "view";
  /** @type {any} */
  let draft = null;
  /** @type {HTMLElement | null} */
  let statusBar = null;
  /** @type {any} */
  let history = null;
  /** @type {HTMLButtonElement | null} */
  let undoBtn = null;
  /** @type {HTMLButtonElement | null} */
  let redoBtn = null;
  let saving = false;

  const mayWork = () => can("user", workspaceName);
  const canEdit = () => (mode === "create" ? true : mayWork() && !task?.archived);

  const updateHistoryButtons = () => {
    if (undoBtn) undoBtn.disabled = !history?.canUndo();
    if (redoBtn) redoBtn.disabled = !history?.canRedo();
  };

  const syncAreaHeight = () => {
    const scrollBox = getScrollContainer ? getScrollContainer() : draft?.area?.closest(".editor-content-scroll");
    autoSizeTextarea(draft?.area, scrollBox);
  };

  const buildStatusBar = (status, editing) => createTaskStatusBar({
    status,
    editing,
    onChange: (nextStatus) => {
      if (!draft || draft.status === nextStatus) return;
      draft.status = nextStatus;
      history?.commit();
      const nextBar = buildStatusBar(nextStatus, true);
      statusBar?.replaceWith(nextBar);
      statusBar = nextBar;
    },
  });

  const makeHistory = (source) => createEditorHistory(
    { title: source?.title || "", content: source?.content || "", status: source?.status || "todo" },
    {
      canEdit: source ? can("user", source.workspace_name || workspaceName) && !source.archived : true,
      getSnapshot: () => ({
        title: draft ? draft.title.value : (source?.title || ""),
        content: draft ? draft.area.value : (source?.content || ""),
        status: draft ? draft.status : (source?.status || "todo"),
      }),
      onUpdate: updateHistoryButtons,
    },
  );

  const buildDraft = (source) => {
    const fields = createEditorFields({
      titleValue: source?.title || "",
      contentValue: source?.content || "",
      titleLabel: "Task title",
      contentLabel: "Task content",
      history,
      onContentInput: syncAreaHeight,
    });
    return { ...fields, status: source?.status || "todo" };
  };

  const isDirty = () => {
    if (!draft) return false;
    if (!task) {
      return Boolean(draft.title.value.trim() || draft.area.value.trim() || draft.status !== "todo");
    }
    return draft.title.value.trim() !== (task.title || "")
      || draft.area.value !== (task.content || "")
      || draft.status !== (task.status || "todo");
  };

  const applySnapshot = (snap) => {
    if (!snap) return;
    if (!draft) draft = buildDraft(task);
    draft.title.value = snap.title;
    draft.area.value = snap.content;
    draft.status = snap.status;
    if (mode === "edit" || mode === "create") {
      syncAreaHeight();
      const nextBar = buildStatusBar(snap.status, true);
      statusBar?.replaceWith(nextBar);
      statusBar = nextBar;
    } else {
      paint();
    }
  };

  const focusTitle = () => {
    if (!draft) return;
    setCaretStart(draft.title);
    draft.title.focus({ preventScroll: true });
  };

  const focusArea = ({ resetScroll = false } = {}) => {
    if (!draft) return;
    setCaretStart(draft.area);
    draft.area.focus({ preventScroll: true });
    if (resetScroll) {
      draft.area.scrollTop = 0;
      const scrollBox = getScrollContainer ? getScrollContainer() : draft.area.closest(".editor-content-scroll");
      if (scrollBox) scrollBox.scrollTop = 0;
    }
  };

  const startEdit = (focusTarget = "area", { resetScroll = false } = {}) => {
    if (!canEdit()) return;
    if (!draft) draft = buildDraft(task);
    mode = task ? "edit" : "create";
    paint();
    syncAreaHeight();
    if (focusTarget === "title") focusTitle();
    else focusArea({ resetScroll });
  };

  const startView = () => {
    if (!task) return;
    history?.commit();
    mode = "view";
    paint();
  };

  function paint() {
    const editing = mode === "edit" || mode === "create";
    const shown = {
      title: draft ? draft.title.value : (task?.title || ""),
      content: draft ? draft.area.value : (task?.content || ""),
      status: draft ? draft.status : (task?.status || "todo"),
    };
    const pinButton = task && mayWork()
      ? createPinButton(Boolean(task.pinned_at), async () => {
        const updated = await attempt(() => updateTask(task, { pinned: !task.pinned_at }));
        if (!updated) return;
        task = updated;
        if (onPinToggled) onPinToggled(updated);
        else { onChanged(updated); paint(); }
      })
      : null;
    const idLabel = task ? taskLabel(task) : "New task";
    const contentNode = editing
      ? h("div", { class: "editor-content-area", "data-testid": "editor-content" },
        h("div", { class: "field", "data-field": "content" }, h("div", { class: "task-content" }, draft.area)))
      : h("div", { class: "editor-content-area", "data-testid": "editor-content" }, renderMarkdown(shown.content));
    statusBar = buildStatusBar(shown.status, editing);
    const bodyNodes = [
      createTaskIdBar(idLabel),
      h("div", { class: "editor-content-scroll", "data-testid": "editor-scroll" },
        contentNode,
        task?.archived ? h("p", { class: "meta" }, "This task is archived.") : null),
      statusBar,
    ];
    const menu = task
      ? taskMoreMenu(task, {
        onChanged: menuOnChanged || onChanged,
        onDeleted,
        ...(onNavigate ? { onNavigate } : {}),
        ...(getChat() !== undefined ? { chat: getChat() } : {}),
        presets: getPresets(),
        queues: getQueues(),
      })
      : null;
    const foot = createEditorFooter({
      editing,
      onPreview: task ? startView : () => {},
      onEdit: () => (task ? startEdit("area", { resetScroll: Boolean(getScrollContainer) }) : draft?.area?.focus()),
      editDisabled: !canEdit(),
      copyValue: () => (draft ? draft.area.value : task?.content) || "",
      menu,
      canEdit: canEdit(),
      history,
      onUndo: () => applySnapshot(history.undo()),
      onRedo: () => applySnapshot(history.redo()),
      updatedAt: task?.updated_at || null,
      ...(!task && cancelOnNew && onCancel ? { cancelText: "Cancel", onCancel } : {}),
      actionText: actionTextFor(task),
      actionClass: actionClassFor(task),
      onAction: onAction || (() => save()),
    });
    undoBtn = foot.undoBtn;
    redoBtn = foot.redoBtn;
    onRender({
      task,
      editing,
      mode,
      idLabel,
      titleControl: editing ? draft.title : null,
      shownTitle: shown.title || idLabel,
      pinButton,
      bodyNodes,
      footer: foot.footer,
    });
  }

  /**
   * Persist the current draft (PATCH for existing task, POST for new task).
   * @param {{
   *   stayInMode?: boolean,
   *   fromBackdrop?: boolean,
   *   silentWhenClean?: boolean,
   *   toastWhenClean?: boolean,
   *   repaintOnSave?: boolean,
   * }} [saveOpts]
   */
  async function save({
    stayInMode = false,
    fromBackdrop = false,
    silentWhenClean = false,
    toastWhenClean = false,
    repaintOnSave = true,
  } = {}) {
    history?.commit();
    if (saving) return { ok: false, saved: null, created: false, clean: false };
    if (!draft) { if (toastWhenClean) toast("Task saved"); return { ok: true, saved: null, created: false, clean: true }; }
    const nextTitle = draft.title.value.trim();
    if (!task && fromBackdrop && !nextTitle && !draft.area.value.trim()) {
      return { ok: true, saved: null, created: false, clean: true };
    }
    if (task && !isDirty()) {
      if (toastWhenClean) toast("Task saved");
      if (!stayInMode && !silentWhenClean) {
        draft = null;
        mode = "view";
      }
      return { ok: true, saved: null, created: false, clean: true };
    }
    if (!nextTitle) {
      toast("Title is required.", true);
      if (mode !== "edit" && mode !== "create") startEdit("title");
      else draft.title.focus();
      return { ok: false, saved: null, created: false, clean: false };
    }
    saving = true;
    try {
      const body = { title: nextTitle, content: draft.area.value, status: draft.status };
      const saved = await attempt(() => (task
        ? updateTask(task, body)
        : createTask(workspaceName, body)));
      if (!saved) return { ok: false, saved: null, created: false, clean: false };
      const created = !task;
      task = saved;
      workspaceName = saved.workspace_name || workspaceName;
      if (!created && stayInMode && mode === "edit") {
        history = makeHistory(saved);
        draft = buildDraft(saved);
      } else {
        draft = null;
        mode = "view";
      }
      toast(created ? "Task created" : "Task saved");
      if (created) {
        onCreated(saved);
      }
      onChanged(saved);
      onSaved(saved);
      if (repaintOnSave && !created) {
        paint();
        if (mode === "edit") syncAreaHeight();
      }
      return { ok: true, saved, created, clean: false };
    } finally {
      saving = false;
    }
  }

  /** Load an existing task into the editor. */
  function load(nextTask, { workspace = null, edit = false, preserveEdit = false } = {}) {
    task = nextTask;
    workspaceName = workspace || nextTask?.workspace_name || currentWorkspace;
    const keepEdit = preserveEdit && mode === "edit";
    if (!keepEdit) {
      mode = edit && canEdit() ? "edit" : "view";
      draft = null;
      history = makeHistory(nextTask);
      if (mode === "edit") draft = buildDraft(nextTask);
    }
    paint();
    if (mode === "edit") syncAreaHeight();
  }

  /** Switch the editor to creating a brand-new task in `ws`. */
  function loadNew(ws) {
    task = null;
    workspaceName = ws || currentWorkspace;
    mode = "create";
    history = makeHistory(null);
    draft = buildDraft(null);
    paint();
    syncAreaHeight();
    focusTitle();
  }

  return {
    load,
    loadNew,
    repaint: paint,
    save,
    isDirty,
    isEditing: () => mode === "edit" || mode === "create",
    hasDraft: () => Boolean(draft),
    getMode: () => mode,
    getTask: () => task,
    setTask: (nextTask) => { task = nextTask; },
    syncAreaHeight,
    focusTitle,
    focusArea,
    destroy: () => { history?.clear(); },
  };
}
