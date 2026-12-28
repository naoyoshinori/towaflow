import { navigate } from "../core/router.js";
import { confirmDialog, h, icon } from "./dom.js";

// The name of a page: the breadcrumb shows it, so the heading is kept for screen readers only.
// When a primary action button sits beside the heading, wrap both in `.listhead`.
/**
 * @param {string} title
 * @param {Node | null} [button]
 * @returns {HTMLElement}
 */
export const pageHead = (title, button = null) => {
  const heading = h("h1", { class: "sr-only" }, title);
  return button ? h("div", { class: "listhead" }, heading, button) : heading;
};

// Standard full-page list layout: centered padded column with sr-only heading, optional intro, and list body.
/**
 * @param {HTMLElement} container
 * @param {{
 *   title: string,
 *   intro?: string | Node | null,
 *   content: Node | Node[],
 *   className?: string | null,
 *   testId?: string | null,
 *   tag?: "div" | "section",
 *   ariaLabel?: string | null,
 * }} options
 * @returns {HTMLElement}
 */
export function renderListPage(container, {
  title,
  intro = null,
  content,
  className = null,
  testId = null,
  tag = "section",
  ariaLabel = null,
}) {
  const cls = ["page-list-shell", "page-padded", className].filter(Boolean).join(" ");
  const introNode = typeof intro === "string" ? h("p", { class: "meta" }, intro) : intro;
  const nodes = Array.isArray(content) ? content : [content];
  const shellEl = h(
    tag,
    {
      class: cls,
      ...(testId ? { "data-testid": testId } : {}),
      ...(ariaLabel ? { "aria-label": ariaLabel } : {}),
    },
    h("h1", { class: "sr-only" }, title),
    introNode,
    ...nodes,
  );
  container.replaceChildren(shellEl);
  return shellEl;
}

// Standard full-page form layout: Back button (with unsaved-changes guard) above a centered form column.
/**
 * @param {HTMLElement} container
 * @param {string} listHash
 * @param {{ el: Node, isDirty?: () => boolean }} form
 * @param {string} label
 */
export function renderFormPage(container, listHash, form, label) {
  const goBack = () => { navigate(listHash); };
  const back = h("button", {
    type: "button",
    class: "btn flat small back-btn",
    onclick: () => {
      if (form.isDirty?.()) {
        confirmDialog("Discard unsaved changes?", goBack, { ok: "Discard", tone: "danger" });
      } else {
        goBack();
      }
    },
  }, icon("back"), "Back");
  container.replaceChildren(
    h("h1", { class: "sr-only" }, label),
    h("div", { class: "page-form-shell page-padded" },
      h("div", { class: "page-back-row", "data-testid": "page-back-row" }, back),
      h("div", { class: "form-wrap page-form", "data-testid": "page-form" }, form.el)),
  );
}
