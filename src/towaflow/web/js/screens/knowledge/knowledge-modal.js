import { attempt } from "../../core/api.js";
import { createKnowledge, createTask, deleteKnowledge, duplicateKnowledge, getKnowledge, getTaskByRef, updateKnowledge } from "../../core/api-client.js";
import { navigate, workspaceRoute } from "../../core/router.js";
import { confirmDialog, h, moreMenu, toast } from "../../ui/dom.js";
import { autoSizeTextarea, createEditorFields, createEditorFooter, createEditorHistory, createEditorModalShell, createPinButton, createTaskIdBar } from "../../ui/editor-surface.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { loadPresets, newChatPresetMenuItems } from "../../core/presets.js";
import { can, currentWorkspace, onSessionClear, setChatDraft, workspaces } from "../../core/state.js";


export const TYPES = [
  ["task", "Task template"], ["instruction", "Instruction"], ["preset", "Preset"], ["note", "Note"],
];
export const MOVE_TARGETS = [
  ["instruction", "Instruction"], ["task", "Task template"], ["preset", "Preset"], ["note", "Note"],
];
const FAVORITE_TYPES = new Set(["instruction", "preset"]);
export const typeLabel = (type) => TYPES.find(([value]) => value === type)?.[1] || type;

function workWorkspace() {
  if (currentWorkspace && can("user", currentWorkspace) && workspaces.some((p) => !p.archived && p.name === currentWorkspace)) {
    return currentWorkspace;
  }
  return workspaces.find((p) => !p.archived && can("user", p.name))?.name || null;
}

export async function createTaskFromKnowledge(item, onDone = () => {}) {
  const ws = workWorkspace();
  if (!ws) {
    toast("There is no Workspace you can add a Task to (it needs the work role in the Workspace).", true);
    return;
  }
  const full = await attempt(() => getKnowledge(item.id));
  if (!full) return;
  const task = await attempt(() => createTask(ws, {
    title: full.title,
    content: full.content || "",
  }));
  if (!task) return;
  onDone();
  navigate(workspaceRoute(ws, "tasks", task.number));
}

let kmPresets = [];
export const refreshKnowledgePresets = () => loadPresets().then((list) => { kmPresets = list; return list; });
onSessionClear(() => { kmPresets = []; });

export async function startChatFromKnowledge(item, onDone = () => {}, { preset = undefined } = {}) {
  const ws = workWorkspace();
  if (!ws) {
    toast("There is no Workspace you can start a Chat in (it needs the work role in the Workspace).", true);
    return;
  }
  const full = await attempt(() => getKnowledge(item.id));
  if (!full) return;
  const text = (full.content || "").trim() || full.title;
  setChatDraft({
    text,
    presetId: preset === undefined ? undefined : (preset ? preset.id : null),
    agentToolName: preset?.agent_tool?.name || null,
  });
  onDone();
  navigate(workspaceRoute(ws, "chat"));
}

/** @param {any} item @param {{ onChanged?: (item?: any) => void, onUpdated?: (item?: any) => void, onDeleted?: (item?: any) => void, onNavigate?: (() => void) | null, className?: string, presets?: any[] | null }} [opts] */
export function knowledgeMoreMenu(item, { onChanged = () => {}, onUpdated = () => {}, onDeleted = () => {}, onNavigate = null, className = "iconbtn small kmenu", presets = null } = {}) {
  const presetList = presets ?? kmPresets;
  const topAction = item.type === "task"
    ? { text: "New Task", onclick: () => createTaskFromKnowledge(item, onDeleted) }
    : item.type === "instruction" || item.type === "preset"
      ? (presetList.length
        ? {
          text: "New Chat",
          children: newChatPresetMenuItems(presetList, (p) => startChatFromKnowledge(item, onDeleted, { preset: p }), { onNewPreset: onNavigate || onDeleted }),
        }
        : { text: "New Chat", onclick: () => startChatFromKnowledge(item, onDeleted) })
      : null;
  const favAction = FAVORITE_TYPES.has(item.type)
    ? {
        text: item.favorited_at ? "Remove from favorites" : "Add to favorites",
        onclick: async () => {
          const next = !item.favorited_at;
          const updated = await attempt(() => updateKnowledge(item.id, { favorite: next }));
          if (updated) {
            toast(next ? "Added to favorites" : "Removed from favorites");
            onUpdated(updated);
            onChanged(updated);
          }
        },
      }
    : null;
  return moreMenu([
    topAction,
    { text: "Make a copy", onclick: async () => {
      const copy = await attempt(() => duplicateKnowledge(item.id));
      if (copy) { toast("Duplicated"); onChanged(copy); }
    } },
    {
      text: "Move to",
      children: MOVE_TARGETS.filter(([value]) => value !== item.type).map(([value, label]) => ({
        text: label,
        onclick: async () => {
          const updated = await attempt(() => updateKnowledge(item.id, { type: /** @type {any} */ (value) }));
          if (updated) {
            toast(`Moved to ${label}`);
            onUpdated(updated);
            onChanged(updated);
          }
        },
      })),
    },
    favAction,
    { text: item.archived ? "Unarchive" : "Archive", dividerBefore: true, onclick: async () => {
      const updated = await attempt(() => updateKnowledge(item.id, { archived: !item.archived }));
      if (updated) {
        toast(item.archived ? "Unarchived" : "Archived");
        onUpdated(updated);
        onChanged(updated);
      }
    } },
    { text: "Delete", danger: true, onclick: () => {
      confirmDialog("Delete this Knowledge item?", async () => {
        if (await attempt(() => deleteKnowledge(item.id)) !== undefined) {
          toast("Knowledge deleted");
          onChanged(item);
          onDeleted(item);
        }
      }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
    } },
  ].filter(Boolean), { ariaLabel: `More actions for ${item.title}`, class: className });
}

// One Knowledge item in a modal: Preview first; clicking title/content enters Edit; clicking outside textarea in Edit returns to Preview;
// closing the modal (backdrop or Close button) saves; Esc cancels. Without `item` it creates one (of `type`) and opens in Edit.
let opening = false;  // an item is being read: a second click must not open a second dialog

/** @param {{ id?: number | null, type?: string, title?: string, content?: string, notice?: string | null, onChanged?: (item?: any) => void, onDeleted?: (item?: any) => void, edit?: boolean }} [opts] */
export async function openKnowledgeModal({ id = null, type = "task", title = "", content = "", notice = null, onChanged = () => {}, onDeleted = () => {}, edit = false } = {}) {
  if (opening || document.querySelector(".knowledge-dialog")) return null;
  let item = null;
  opening = true;
  try {
    const [, loaded] = await Promise.all([
      refreshKnowledgePresets(),
      id !== null ? attempt(() => getKnowledge(id)) : Promise.resolve(null),
    ]);
    if (id !== null && !loaded) return null;
    item = loaded;
  } finally { opening = false; }
  const isEditable = () => !item || (can("user", null) && !item.archived);
  const canEdit = isEditable();
  let mode = !item || (edit && canEdit) ? "edit" : "view";
  let saving = false;
  let draft = null;  // { title, type, area }: the edit in progress
  let undoBtn = null;
  let redoBtn = null;

  const updateHistoryButtons = () => {
    if (undoBtn) undoBtn.disabled = !history.canUndo();
    if (redoBtn) redoBtn.disabled = !history.canRedo();
  };
  const history = createEditorHistory(
    { title: item?.title ?? title, content: item?.content ?? content },
    {
      canEdit,
      getSnapshot: () => ({
        title: draft ? draft.title.value : (item?.title ?? title),
        content: draft ? draft.area.value : (item?.content ?? content),
      }),
      onUpdate: updateHistoryButtons,
    },
  );

  const changed = () => !!draft && (!item || draft.title.value.trim() !== item.title || draft.area.value !== item.content);
  const { dialog, mount, close: closeShell } = createEditorModalShell({
    className: "panel task-dialog knowledge-dialog editor-surface",
    ariaLabel: "Knowledge details",
    onBackdrop: () => saveAndClose({ fromBackdrop: true }),
    onEscape: () => close(),
  });
  const close = () => { history.clear(); closeShell(); };

  const syncAreaHeight = () => autoSizeTextarea(draft?.area, dialog.querySelector(".editor-content-scroll") || dialog.querySelector(".panel-body"));

  const applySnapshot = (snap) => {
    if (!snap) return;
    if (!draft) makeDraft();
    draft.title.value = snap.title;
    draft.area.value = snap.content;
    if (mode === "edit") syncAreaHeight();
    else paint();
  };

  const makeDraft = () => {
    const fields = createEditorFields({
      titleValue: item?.title ?? title,
      contentValue: item?.content ?? content,
      titleLabel: "Knowledge title",
      contentLabel: "Knowledge content",
      history,
      onContentInput: syncAreaHeight,
    });
    draft = { ...fields, type: item?.type || type };
  };

  const setCaretStart = (el) => {
    try { el.setSelectionRange(0, 0); } catch {}
  };

  const startEdit = (focusTarget = "area") => {
    if (!isEditable()) return;
    if (!draft) makeDraft();
    mode = "edit";
    paint();
    syncAreaHeight();
    if (focusTarget === "title") {
      setCaretStart(draft.title);
      draft.title.focus({ preventScroll: true });
    } else {
      setCaretStart(draft.area);
      draft.area.focus({ preventScroll: true });
      draft.area.scrollTop = 0;
      const scrollBox = dialog.querySelector(".editor-content-scroll") || dialog.querySelector(".panel-body");
      if (scrollBox) scrollBox.scrollTop = 0;
    }
  };
  const startView = () => { history.commit(); mode = "view"; paint(); };

  const saveAndClose = async ({ fromBackdrop = false } = {}) => {
    history.commit();
    if (saving) return;
    if (!draft) { close(); return; }
    const nextTitle = draft.title.value.trim();
    const nextContent = draft.area.value;
    if (!item && fromBackdrop && !nextTitle && !nextContent.trim()) { close(); return; }
    if (!changed()) { close(); return; }
    if (!nextTitle) {
      toast("Title is required.", true);
      if (mode !== "edit") startEdit("title");
      else draft.title.focus();
      return;
    }
    saving = true;
    try {
      const body = { type: draft.type, title: nextTitle, content: nextContent };
      const saved = await attempt(() => (item ? updateKnowledge(item.id, body) : createKnowledge(body)));
      if (!saved) return;
      toast("Knowledge saved");
      onChanged(saved);
      close();
    } finally {
      saving = false;
    }
  };

  function paint() {
    const editing = mode === "edit";
    const shown = { title: draft ? draft.title.value : item?.title, content: draft ? draft.area.value : item?.content };
    const pinButton = item && can("user", null)
      ? createPinButton(Boolean(item?.pinned_at), async () => {
        const updated = await attempt(() => updateKnowledge(item.id, { pinned: !item.pinned_at }));
        if (updated) { item = updated; onChanged(updated); paint(); }
      })
      : null;
    const header = h("header", { class: "panel-header" },
      editing ? draft.title : h("h2", { class: "panel-title" }, shown.title || "New Knowledge"),
      pinButton);
    const contentAreaNode = editing
      ? h("div", { class: "knowledge-content-area editor-content-area", "data-testid": "editor-content-area" },
        h("div", { class: "field", "data-field": "content" }, h("div", { class: "task-content" }, draft.area)))
      : h("div", { class: "knowledge-content-area editor-content-area", "data-testid": "editor-content-area" }, renderMarkdown(shown.content));
    const body = notice
      ? h("div", { class: "panel-body", "data-testid": "editor-modal-body" },
        createTaskIdBar(notice),
        h("div", { class: "editor-content-scroll" },
          contentAreaNode,
          item?.archived ? h("p", { class: "meta" }, "This item is archived.") : null))
      : h("div", { class: "panel-body", "data-testid": "editor-modal-body" },
        contentAreaNode,
        item?.archived ? h("p", { class: "meta" }, "This item is archived.") : null);
    const menu = item && can("user", null)
      ? knowledgeMoreMenu(item, {
        className: "iconbtn small",
        onChanged,
        onUpdated: (updated) => {
          item = updated;
          if (draft) draft.type = updated.type;
          if (!isEditable() && mode === "edit") mode = "view";
          paint();
        },
        onDeleted: (deleted) => {
          if (deleted) onDeleted(deleted);
          close();
        },
      })
      : null;
    const editable = isEditable();
    const foot = createEditorFooter({
      editing,
      onPreview: startView,
      onEdit: () => startEdit("area"),
      editDisabled: !editable,
      copyValue: () => (draft ? draft.area.value : item?.content) || "",
      menu,
      canEdit: editable,
      history,
      onUndo: () => applySnapshot(history.undo()),
      onRedo: () => applySnapshot(history.redo()),
      updatedAt: item?.updated_at,
      ...(item
        ? { onClose: saveAndClose }
        : { cancelText: "Cancel", onCancel: close, actionText: "Save", actionClass: "btn primary", onAction: () => saveAndClose() }),
    });
    undoBtn = foot.undoBtn;
    redoBtn = foot.redoBtn;
    dialog.replaceChildren(header, body, foot.footer);
  }

  if (mode === "edit") makeDraft();
  paint();
  mount();
  if (mode === "edit") {
    syncAreaHeight();
    draft.title.focus({ preventScroll: true });
  } else {
    const modeSwitch = dialog.querySelector(".mode-switch");
    if (modeSwitch instanceof HTMLElement) modeSwitch.focus();
  }
  return close;
}
// Save to Knowledge (the Knowledge system grant): a new item to check and save. Without the grant nothing opens.
export function saveToKnowledge(fields) {
  if (!can("user", null)) { toast("Saving to Knowledge needs the user role.", true); return null; }
  return openKnowledgeModal(fields);
}

// A Task as a Task template in Knowledge: the dialog opens with the Task's title and content (the Task is not changed).
export async function saveTaskAsTemplate(task) {
  const full = await attempt(() => getTaskByRef(task));
  if (full) await saveToKnowledge({ type: "task", title: full.title, content: full.content || "", notice: "This will be saved as a Task template in Knowledge." });
}
