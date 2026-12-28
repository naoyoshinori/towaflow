import { STAGES, label } from "../core/common.js";
import { formatEditedAt, when } from "../core/format.js";
import { copyIconButton, h, icon, iconButton, openDialog, statusPill } from "./dom.js";

export function autoSizeTextarea(area, scrollContainer = null) {
  if (!area) return;
  const prevScroll = scrollContainer ? scrollContainer.scrollTop : 0;
  area.style.height = "auto";
  area.style.height = `${area.scrollHeight}px`;
  // Second pass: if growing made a classic scrollbar appear and narrowed the width, re-measure wrapped height.
  if (area.scrollHeight > area.clientHeight) {
    area.style.height = `${area.scrollHeight}px`;
  }
  area.scrollTop = 0;
  if (scrollContainer && prevScroll > 0) scrollContainer.scrollTop = prevScroll;
  // Guard against post-paste browser caret scrolling inside an overflow:hidden textarea.
  requestAnimationFrame(() => {
    if (!area.isConnected) return;
    if (area.scrollHeight > area.clientHeight) {
      area.style.height = `${area.scrollHeight}px`;
    }
    if (area.scrollTop !== 0) area.scrollTop = 0;
  });
}

/** @param {any} initialSnapshot @param {{ canEdit?: boolean, getSnapshot?: () => any, onUpdate?: () => void, delayMs?: number }} [opts] */
export function createEditorHistory(initialSnapshot, { canEdit = true, getSnapshot, onUpdate = () => {}, delayMs = 600 } = {}) {
  const entries = [initialSnapshot];
  let index = 0;
  let timer = 0;

  const same = (a, b) => {
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every((k) => a[k] === b[k]);
  };

  const commit = () => {
    clearTimeout(timer);
    if (!canEdit || !getSnapshot) return;
    const snap = getSnapshot();
    if (!snap || same(snap, entries[index])) return;
    entries.splice(index + 1);
    entries.push(snap);
    index = entries.length - 1;
    onUpdate();
  };

  const schedule = () => {
    clearTimeout(timer);
    timer = window.setTimeout(commit, delayMs);
  };

  const step = (delta) => {
    clearTimeout(timer);
    const next = index + delta;
    if (!canEdit || next < 0 || next >= entries.length) return null;
    index = next;
    onUpdate();
    return entries[index];
  };

  return {
    commit,
    schedule,
    clear: () => clearTimeout(timer),
    undo: () => step(-1),
    redo: () => step(1),
    canUndo: () => canEdit && index > 0,
    canRedo: () => canEdit && index < entries.length - 1,
  };
}

export function createEditorFields({
  titleValue = "",
  contentValue = "",
  titleLabel = "Title",
  contentLabel = "Content",
  history = null,
  onContentInput = () => {},
}) {
  const area = h("textarea", {
    class: "content-input",
    "aria-label": contentLabel,
    placeholder: "Content",
    spellcheck: "true",
    oninput: (e) => { onContentInput(); if (!e.isComposing) history?.schedule(); },
    oncompositionend: () => history?.commit(),
    onblur: () => history?.commit(),
    onchange: () => history?.commit(),
  });
  area.value = contentValue;
  if (typeof ResizeObserver === "function") {
    let lastWidth = 0;
    const ro = new ResizeObserver(() => {
      const w = area.clientWidth;
      if (w > 0 && w !== lastWidth) {
        const hadWidth = lastWidth > 0;
        lastWidth = w;
        if (hadWidth) onContentInput();
      }
    });
    ro.observe(area);
  }
  const title = h("input", {
    type: "text",
    class: "title-input",
    "aria-label": titleLabel,
    placeholder: "Title",
    value: titleValue,
    oninput: (e) => { if (!e.isComposing) history?.schedule(); },
    oncompositionend: () => history?.commit(),
    onblur: () => history?.commit(),
    onchange: () => history?.commit(),
  });
  return { title, area };
}

export function createEditorModalShell({ className, ariaLabel, onBackdrop, onEscape }) {
  return openDialog({ className, ariaLabel, onBackdrop, onEscape });
}

export function createModeSwitch(name, text, pressed, onclick, disabled = false) {
  return h("button", {
    type: "button",
    class: "iconbtn small mode-switch",
    title: text,
    "aria-label": text,
    "aria-pressed": String(pressed),
    disabled,
    onclick,
  }, icon(name));
}

export function createPinButton(pinned, onclick) {
  return h("button", {
    type: "button",
    class: "iconbtn small pin-toggle" + (pinned ? " pin-on" : ""),
    title: pinned ? "Unpin" : "Pin",
    "aria-label": pinned ? "Unpin" : "Pin",
    "aria-pressed": String(pinned),
    onclick,
  }, icon("pin"));
}

export function createEditorFooter({
  editing,
  onPreview,
  onEdit,
  editDisabled = false,
  copyValue,
  menu = null,
  canEdit = true,
  history = null,
  onUndo = null,
  onRedo = null,
  updatedAt = null,
  cancelText = null,
  onCancel = null,
  actionText = "Close",
  actionClass = "btn flat",
  onAction = null,
  onClose = null,
}) {
  const undoBtn = canEdit && history
    ? iconButton("undo", "Undo", onUndo, { class: "small", disabled: !history.canUndo() })
    : null;
  const redoBtn = canEdit && history
    ? iconButton("redo", "Redo", onRedo, { class: "small", disabled: !history.canRedo() })
    : null;
  const historyGroup = canEdit && history
    ? h("span", { class: "editor-history-group" }, undoBtn, redoBtn)
    : null;
  const tools = h("div", { class: "panel-tools", "data-testid": "editor-footer-tools" },
    createModeSwitch("eye", "Preview", !editing, onPreview),
    createModeSwitch("edit", "Edit", editing, onEdit, !canEdit || editDisabled),
    copyIconButton("Copy", copyValue, { class: "small" }),
    menu,
    historyGroup);
  const exactEdited = updatedAt ? when(updatedAt) : "—";
  const editedLabel = updatedAt ? h("span", { class: "meta editor-edited-at knowledge-edited-at", "data-testid": "editor-edited-at", title: exactEdited === "—" ? null : exactEdited }, formatEditedAt(updatedAt)) : null;
  const cancelBtn = cancelText ? h("button", { type: "button", class: "btn flat", onclick: onCancel || onClose }, cancelText) : null;
  const actionBtn = h("button", { type: "button", class: actionClass, onclick: onAction || onClose }, actionText);
  const footer = h("footer", { class: "panel-footer" },
    tools,
    h("div", { class: "panel-footer-right", "data-testid": "editor-footer-actions" }, editedLabel, cancelBtn, actionBtn));
  return { footer, undoBtn, redoBtn, cancelBtn, actionBtn };
}

/** @param {{ status: string, editing: boolean, onChange?: (status: string) => void }} opts */
export function createTaskStatusBar({ status, editing, onChange = () => {} }) {
  const control = editing
    ? h("div", { class: "status-pill-group", role: "radiogroup", "aria-label": "Task status" },
      STAGES.map((s) => h("button", {
        type: "button",
        role: "radio",
        class: `status-pill s-${s}` + (s === status ? " is-selected" : ""),
        "aria-checked": String(s === status),
        onclick: () => onChange(s),
      }, label(s))))
    : statusPill(status);
  return h("div", { class: "editor-status-bar", "data-testid": "editor-status-bar", "data-field": "status" },
    h("span", { class: "editor-status-label" }, "Status:"),
    control);
}

export function createTaskIdBar(text) {
  return h("div", { class: "editor-id-bar", "data-testid": "editor-id-bar" },
    h("span", { class: "editor-id", "data-testid": "editor-id" }, text));
}
