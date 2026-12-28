import { h } from "./dom.js";

/**
 * Shared dirty-tracking and single-flight save guard for entity forms.
 * @param {() => string} snapshot
 */
export function createFormGuard(snapshot) {
  let saved = snapshot();
  let saving = false;
  /** @type {Set<() => void>} */
  const listeners = new Set();
  const notify = () => { for (const fn of listeners) fn(); };
  return {
    isDirty: () => snapshot() !== saved,
    isSaving: () => saving,
    markSaved: () => { saved = snapshot(); notify(); },
    sync: notify,
    /** @param {() => void} fn */
    onChange: (fn) => {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    },
    /** @template T @param {() => Promise<T>} fn @returns {Promise<T | undefined>} */
    async run(fn) {
      if (saving) return undefined;
      saving = true;
      notify();
      try { return await fn(); } finally { saving = false; notify(); }
    },
  };
}

/**
 * Keep Save and Cancel buttons enabled only when the form has unsaved changes (and is not saving).
 * Listens to bubbling native input/change events on `el` so standard controls stay in sync automatically.
 * @param {ReturnType<typeof createFormGuard>} guard
 * @param {HTMLElement} el
 * @param {{ save?: HTMLButtonElement | null, cancel?: HTMLButtonElement | null }} buttons
 */
export function bindFormActions(guard, el, { save = null, cancel = null }) {
  const sync = () => {
    const disabled = guard.isSaving() || !guard.isDirty();
    if (save) save.disabled = disabled;
    if (cancel) cancel.disabled = disabled;
  };
  guard.onChange(sync);
  el.addEventListener("input", guard.sync);
  el.addEventListener("change", guard.sync);
  sync();
}

/**
 * Standard labeled form field wrapper with optional hint and inline error slot.
 * @param {{
 *   id?: string | null,
 *   name?: string | null,
 *   label: string,
 *   input: Node | Node[],
 *   hint?: string | Node | null,
 *   error?: Node | null,
 *   className?: string | null,
 * }} options
 * @returns {HTMLElement}
 */
export function fieldRow({ id = null, name = null, label, input, hint = null, error = null, className = null }) {
  const cls = ["field", className].filter(Boolean).join(" ");
  const hintNode = typeof hint === "string" ? h("p", { class: "hint" }, hint) : hint;
  const inputs = Array.isArray(input) ? input : [input];
  return h(
    "div",
    { class: cls, ...(name ? { "data-field": name } : {}) },
    h("label", id ? { for: id } : null, label),
    ...inputs,
    hintNode,
    error,
  );
}

/**
 * Standard <select> builder with optional empty placeholder option.
 * @param {{
 *   id?: string | null,
 *   options: Array<[string, string]>,
 *   value?: string | null,
 *   emptyLabel?: string | null,
 *   disabled?: boolean,
 *   testId?: string | null,
 *   onchange?: ((event: Event) => void) | null,
 * }} options
 * @returns {HTMLSelectElement}
 */
export function selectField({
  id = null,
  options,
  value = "",
  emptyLabel = null,
  disabled = false,
  testId = null,
  onchange = null,
}) {
  const current = value == null ? "" : String(value);
  const children = [];
  if (emptyLabel !== null) {
    children.push(h("option", { value: "", selected: !current }, emptyLabel));
  }
  for (const [optValue, optText] of options) {
    children.push(h("option", { value: optValue, selected: optValue === current }, optText));
  }
  return h(
    "select",
    {
      ...(id ? { id } : {}),
      ...(disabled ? { disabled: true } : {}),
      ...(testId ? { "data-testid": testId } : {}),
      ...(onchange ? { onchange } : {}),
    },
    ...children,
  );
}

/**
 * Standard form footer action bar.
 * @param {...(Node | null | undefined | false)} buttons
 * @returns {HTMLElement}
 */
export const formActions = (...buttons) => h("div", { class: "form-actions" }, ...buttons.filter(Boolean));
