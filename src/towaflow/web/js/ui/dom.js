import { label } from "../core/common.js";
import { pauseRefreshes, resumeRefreshes } from "../core/events.js";
import { ago, when } from "../core/format.js";
/** @type {HTMLElement | null} */
export const app = document.getElementById("app");

// A click handler that returns a Promise (a request) is not run again while that Promise is pending, so a double
// click cannot send a write twice. A button's own `disabled` stays as the caller set it.
function once(handler) {
  let pending = false;
  return /** @this {unknown} */ function (event) {
    if (pending) return undefined;
    const result = handler.call(this, event);
    if (result && typeof result.then === "function") {
      pending = true;
      const done = () => { pending = false; };
      result.then(done, (error) => { done(); throw error; });
    }
    return result;
  };
}

/**
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} tag
 * @param {Record<string, any> | null} [props]
 * @param {...any} kids
 * @returns {HTMLElementTagNameMap[K]}
 */
export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "onclick") el.addEventListener("click", once(value));
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, String(value));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

// A name edited in place, as the last part of a breadcrumb (a Chat title, a Queue name): a button that turns into a
// field. Enter or leaving the field saves, Escape keeps the name; `onSave(value)` runs only for a new, non-empty value
// and once per edit (the field is gone when the screen repaints, which must not save again); `onDone()` runs after
// either, to repaint. `hint` is the button's title, `label` the field's accessible name.
/**
 * @param {{ text: string, hint: string, label: string, onSave: (value: string) => any, onDone?: () => void }} options
 * @returns {HTMLElement}
 */
export function editableTitle({ text, hint, label, onSave, onDone = () => {} }) {
  const show = h("button", { type: "button", class: "title-edit", title: hint, onclick: () => {
    const field = h("input", { type: "text", class: "title-input", "data-transient-ui": "", value: text, "aria-label": label });
    let finished = false;
    const done = async (save) => {
      if (finished) return;
      finished = true;
      const value = field.value.trim();
      if (save && value && value !== text) await onSave(value);
      if (field.isConnected) field.replaceWith(show);
      onDone();
    };
    field.addEventListener("keydown", (e) => { if (e.key === "Enter") done(true); if (e.key === "Escape") done(false); });
    field.addEventListener("blur", () => done(true));
    show.replaceWith(field);
    field.focus();
    field.select();
  } }, h("span", { class: "title-text" }, text));
  return show;
}

/**
 * Replace a title text element with a borderless, transparent inline text input.
 * Enter or blur saves (when non-empty and changed); Escape restores the original title.
 *
 * @param {{
 *   target: HTMLElement,
 *   text: string,
 *   label?: string,
 *   onStart?: () => void,
 *   onSave: (value: string) => Promise<boolean | void> | boolean | void,
 *   onDone?: (info: { changed: boolean }) => void,
 * }} options
 */
export function startInlineRename({
  target,
  text,
  label: fieldLabel = "Name",
  onStart,
  onSave,
  onDone,
}) {
  if (!target.isConnected) return;
  const field = /** @type {HTMLInputElement} */ (
    h("input", {
      type: "text",
      class: "inline-rename-input",
      "data-transient-ui": "",
      value: text,
      "aria-label": fieldLabel,
      onclick: (e) => e.stopPropagation(),
      onmousedown: (e) => e.stopPropagation(),
    })
  );

  let finished = false;
  const done = async (save) => {
    if (finished) return;
    finished = true;
    const value = field.value.trim();
    const changed = Boolean(save && value && value !== text);
    if (changed) target.textContent = value;
    if (field.isConnected) field.replaceWith(target);
    onDone?.({ changed });
    try {
      if (changed) {
        const ok = await onSave(value);
        if (ok === false) target.textContent = text;
      }
    } finally {
      resumeRefreshes();
    }
  };

  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      e.stopPropagation();
      done(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      done(false);
    }
  });
  field.addEventListener("blur", () => {
    done(true);
  });

  pauseRefreshes();
  onStart?.();
  target.replaceWith(field);
  field.focus();
  field.select();
}

// The primary "New" button at the head of a list or settings section.
/**
 * @param {(event: MouseEvent) => any} onclick
 * @param {string} [text]
 * @returns {HTMLElement}
 */
export const newButton = (onclick, text = "New") => h("button", { type: "button", class: "btn primary", onclick }, text);

// Relative timestamp ("N hours ago", etc.) with local "YYYY-MM-DD HH:MM" hover tooltip.
/**
 * @param {string | null | undefined} iso
 * @returns {HTMLElement}
 */
export const agoSpan = (iso) => {
  const exact = when(iso);
  return h("span", { title: exact === "—" ? null : exact }, ago(iso));
};

// A coloured dot and the state name, as lists and detail panels show a Task or Job status.
/**
 * @param {string} status
 * @returns {HTMLElement}
 */
export const statusPill = (status) => h("span", { class: `status-pill s-${status}` }, label(status));

export { SVG_NS, ICONS, icon, iconButton, copyIconButton, brandLogo } from "./icons.js";
export { closePopup, isMenuOpenIn, onPopupClose, openPopupMenu, openChipMenu, openFlyoutMenu, moreMenu } from "./menu.js";
export { toastTimer, setToastSink, toast } from "./toast.js";
export { openDialog, confirmDialog } from "./dialog.js";

// Global UI overlay/popup/inline-edit state queries so callers avoid raw cross-module CSS selectors.
export const hasOpenOverlay = () => Boolean(document.querySelector(".overlay"));
export const hasOpenPopup = () => Boolean(document.querySelector(".menu.popup"));
export const hasOpenModalOrPopup = () => Boolean(document.querySelector(".overlay, .menu.popup"));
export const isEditingInlineTitle = () => Boolean(document.querySelector(".crumb input"));
