import { navigate } from "../../core/router.js";
import { h } from "../../ui/dom.js";
import { loadPresets } from "../../core/presets.js";
import { setRight } from "../../shell/right-panel.js";
import { currentWorkspace, workspaceUrl } from "../../core/state.js";
import { createTaskEditor } from "./task-editor.js";
import { loadWorkspaceQueues } from "./task-menu.js";

// The Task details in the right panel, sharing the same layout as the Task & Knowledge modals:
//   header  Title + TASK#number (or "New task") below + Pin (+ panel close/back);
//   body    Scrollable Content + fixed 1-line Status bar below;
//   footer  Preview / Edit / Copy / More menu (with New Chat & Go to Chat) / Undo / Redo + Edited timestamp + Save (.btn.primary).
// Clicking Save persists changes and keeps the right panel open.
// Open Task details in the modal when the workspace area beside the left navigation is narrower than 82rem (1312px).
export function useTaskModal() {
  const rootFs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const center = document.querySelector(".center-panel");
  const right = document.querySelector(".right-panel");
  const workWidth = (center?.getBoundingClientRect().width || 0)
    + (right instanceof HTMLElement && !right.hidden ? right.getBoundingClientRect().width : 0);
  return (workWidth > 0 ? workWidth : window.innerWidth) < 82 * rootFs;
}

/** @param {{ onChanged: (updated?: any) => void, onBack: () => void, onDeleted?: () => void, backLabel?: string, onCreated?: (created?: any) => void }} opts */
export function createTaskDetailPanel({ onChanged, onBack, onDeleted = () => { navigate(workspaceUrl("tasks")); }, backLabel = "Back to the list", onCreated }) {
  let currentChat = undefined;
  let presets = [];
  let queues = [];

  const editor = createTaskEditor({
    onChanged,
    onCreated,
    onDeleted,
    onCancel: onBack,
    onPinToggled: () => onChanged(),
    getPresets: () => presets,
    getQueues: () => queues,
    getChat: () => currentChat,
    actionTextFor: () => "Save",
    actionClassFor: () => "btn primary",
    onAction: async () => {
      if (editor.getMode() === "create") {
        await editor.save({ repaintOnSave: false });
        return;
      }
      await editor.save({ stayInMode: true, toastWhenClean: true });
    },
    onRender: ({ mode, titleControl, shownTitle, pinButton, bodyNodes, footer }) => {
      const headerTitle = h("span", { class: "editor-header-main" },
        titleControl || h("span", { class: "editor-title-text" }, shownTitle));
      const handleBack = mode === "create"
        ? onBack
        : async () => {
          const res = await editor.save({ repaintOnSave: false });
          if (res.ok) onBack?.();
        };
      setRight({
        ariaLabel: "Task details",
        editor: true,
        crumb: false,
        title: headerTitle,
        onBack: handleBack,
        backLabel,
        ...(pinButton ? { tools: [pinButton] } : {}),
        body: bodyNodes,
        footer,
      });
    },
  });

  Promise.all([loadPresets(), loadWorkspaceQueues(currentWorkspace)]).then(([presetList, queueList]) => {
    presets = presetList;
    queues = queueList;
    if (editor.getTask() && editor.getMode() !== "create") editor.repaint();
  });

  return {
    render: (task, chat) => {
      currentChat = chat;
      editor.load(task, { preserveEdit: true });
    },
    renderNew: (workspaceName) => {
      currentChat = undefined;
      editor.loadNew(workspaceName);
    },
    isDirty: () => editor.isDirty(),
    isEditing: () => editor.isEditing(),
    saveIfDirty: async () => {
      if (editor.getMode() !== "edit" || !editor.hasDraft() || !editor.getTask()) return true;
      const res = await editor.save({ repaintOnSave: false });
      return res.ok;
    },
  };
}
