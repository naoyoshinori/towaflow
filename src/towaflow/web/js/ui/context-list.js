// Shared collapsible Instruction / context list rows used by the chat composer,
// Preset form, and sent user message bubbles.

import { h } from "./dom.js";
import { icon } from "./icons.js";

/**
 * Build the header bar of a `.context-row`: book icon, title, chevron, and optional right-side actions.
 * @param {{
 *   title: string,
 *   open?: boolean,
 *   disabled?: boolean,
 *   titleTestId?: string,
 *   titleAttr?: string,
 *   onToggle?: () => void,
 *   actions?: HTMLElement[],
 * }} opts
 */
export function buildContextRowHead({
  title,
  open = false,
  disabled = false,
  titleTestId = "",
  titleAttr = "",
  onToggle = null,
  actions = [],
}) {
  const leadIcon = h("span", {
    class: "context-kind",
    "data-testid": "context-kind",
    "aria-hidden": "true",
    "data-kind": "knowledge",
  }, icon("knowledge"));

  const titleSpan = h("span", {
    class: "context-title",
    ...(titleTestId ? { "data-testid": titleTestId } : {}),
  }, title);

  const chevron = h("span", {
    class: "context-chevron",
    "aria-hidden": "true",
  }, icon("chevron"));

  const trigger = h("button", {
    type: "button",
    class: "context-trigger",
    "data-testid": "context-trigger",
    "aria-expanded": String(Boolean(open)),
    ...(disabled ? { disabled: true } : {}),
    ...(titleAttr ? { title: titleAttr } : {}),
    ...(onToggle ? { onclick: onToggle } : {}),
  }, leadIcon, titleSpan, chevron);

  const actionGroup = actions.length
    ? h("div", { class: "context-actions", "data-testid": "context-actions" }, ...actions)
    : null;

  const head = h("div", { class: "context-head" }, trigger, actionGroup);
  return { head, trigger };
}

/**
 * Build the full-row "+ Add instruction" trigger row inside a `.context-list`.
 * @param {{
 *   label?: string,
 *   disabled?: boolean,
 *   testId?: string,
 *   hasPopup?: "menu" | "dialog",
 *   onClick?: (anchor: HTMLButtonElement, positionAnchor: HTMLElement) => void,
 * }} opts
 */
export function buildContextAddRow({
  label = "Add instruction",
  disabled = false,
  testId = "",
  hasPopup = "menu",
  onClick = null,
} = {}) {
  const inner = h("span", { class: "context-add-inner" }, icon("plus"), h("span", null, label));
  const popupAttrs = hasPopup === "menu"
    ? { "aria-haspopup": "menu", "aria-expanded": "false" }
    : { "aria-haspopup": hasPopup };
  const button = /** @type {HTMLButtonElement} */ (h("button", {
    type: "button",
    class: "context-add",
    ...(testId ? { "data-testid": testId } : {}),
    ...popupAttrs,
    disabled: Boolean(disabled),
    onclick: () => onClick?.(button, inner),
  }, inner));
  return h("div", { class: "context-add-row" }, button);
}
