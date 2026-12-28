import { attempt } from "../../core/api.js";
import { getTaskByRef } from "../../core/api-client.js";
import { h } from "../../ui/dom.js";
import { createEditorModalShell } from "../../ui/editor-surface.js";
import { loadPresets } from "../../core/presets.js";
import { currentWorkspace } from "../../core/state.js";
import { createTaskEditor } from "./task-editor.js";
import { loadWorkspaceQueues } from "./task-menu.js";

// The Task details in a modal child view, sharing the Knowledge modal layout:
//   header  Title (heading in Preview, borderless input in Edit) + TASK#number (or "New task") below + Pin;
//   body    Scrollable Content (Markdown in Preview, borderless auto-sizing textarea in Edit) + fixed 1-line Status bar below;
//   footer  Preview / Edit / Copy / More menu (with New Chat) / Undo / Redo on left, Edited timestamp + Close (or Save for new) on right.
let opening = false;

/** @param {any} [opened] @param {{ onChanged?: (task?: any) => void, onSaved?: (task?: any) => void, edit?: boolean, workspace?: string | null }} [opts] */
export async function openTaskModal(opened = null, { onChanged = () => {}, onSaved = () => {}, edit = false, workspace: workspaceArg = null } = {}) {
  if (opening || document.querySelector('.task-dialog[aria-label="Task details"]')) return null;
  let task = opened;
  let presets = [];
  let queues = [];
  const initialWorkspace = workspaceArg || task?.workspace_name || currentWorkspace;
  opening = true;
  try {
    const [loadedPresets, loadedQueues, fullTask] = await Promise.all([
      loadPresets(),
      loadWorkspaceQueues(initialWorkspace),
      task && task.content === undefined ? attempt(() => getTaskByRef(task)) : Promise.resolve(task),
    ]);
    presets = loadedPresets;
    queues = loadedQueues;
    if (task && !fullTask) return null;
    task = fullTask;
  } finally { opening = false; }

  const workspaceName = workspaceArg || task?.workspace_name || currentWorkspace;
  let editor = null;

  const { dialog, back, mount, close: closeShell } = createEditorModalShell({
    className: "panel task-dialog editor-surface",
    ariaLabel: "Task details",
    onBackdrop: () => saveAndClose({ fromBackdrop: true }),
    onEscape: () => close(),
  });
  const close = () => { editor?.destroy(); closeShell(); };

  const reread = async () => {
    const current = editor?.getTask();
    if (!current) return;
    try {
      const fresh = await getTaskByRef(current);
      editor.setTask(fresh);
      if (!editor.hasDraft()) editor.repaint();
    } catch (error) {
      if (error.status === 404) { close(); onChanged(); }
    }
  };

  const saveAndClose = async ({ fromBackdrop = false } = {}) => {
    if (!editor) { close(); return; }
    const res = await editor.save({ fromBackdrop, repaintOnSave: false });
    if (res.ok) close();
  };

  editor = createTaskEditor({
    getScrollContainer: () => dialog.querySelector(".editor-content-scroll"),
    onChanged,
    onSaved,
    onDeleted: close,
    onNavigate: close,
    onCancel: close,
    onAction: () => saveAndClose(),
    actionTextFor: (current) => (current ? "Close" : "Save"),
    actionClassFor: (current) => (current ? "btn flat" : "btn primary"),
    getPresets: () => presets,
    getQueues: () => queues,
    menuOnChanged: async (updated) => {
      onChanged(updated);
      if (back.isConnected) await reread();
    },
    onRender: ({ titleControl, shownTitle, pinButton, bodyNodes, footer }) => {
      const header = h("header", { class: "panel-header" },
        h("div", { class: "editor-header-main" },
          titleControl || h("h2", { class: "panel-title" }, shownTitle)),
        pinButton);
      const body = h("div", { class: "panel-body" }, ...bodyNodes);
      dialog.replaceChildren(header, body, footer);
    },
  });

  if (!task) editor.loadNew(workspaceName);
  else editor.load(task, { workspace: workspaceName, edit });

  mount();
  if (editor.isEditing()) {
    editor.syncAreaHeight();
    editor.focusTitle();
  } else {
    const modeSwitch = dialog.querySelector(".mode-switch");
    if (modeSwitch instanceof HTMLElement) modeSwitch.focus();
  }
  return close;
}
