import { h, icon } from "./dom.js";
import { ARCHIVE_OPTIONS, PERIOD_PRESETS, initialFilter, isInitial, toggleChip } from "./list-logic.js";

// The search field and the filter chips under it that the lists share (the data tables, the Chat list of the left
// panel, Knowledge): a field with a search icon and an in-field ×, searching on Enter or the icon, and one row of chips
// that apply when changed.
//
// config:
//   state        { q, filters }: the search text and the value of each filter (see initialFilter in list-logic.js)
//   filters      [{ key, kind: "archive" | "multi" | "period", label, param, options }]
//   placeholder  the field's placeholder and accessible name
//   actions      nodes after the field (the screen's New button)
//   onChange()   after the search or a chip changed (the state is already updated)
export function createFilterBar(config) {
  const { state } = config;
  const filters = config.filters || [];
  let draft = state.q || "";
  for (const filter of filters) if (state.filters[filter.key] === undefined) state.filters[filter.key] = initialFilter(filter);
  const placeholder = config.placeholder || "Search";
  const field = h("input", { type: "search", class: "data-search", placeholder, "aria-label": placeholder, value: draft, autocomplete: "off",
    oninput: () => { draft = field.value; syncClear(); } });
  // The × inside the field empties the search at once; there is no Clear button beside the toolbar.
  const clear = h("button", { type: "button", class: "iconbtn small search-clear", "aria-label": "Clear search", title: "Clear search", onclick: () => { draft = ""; field.value = ""; syncClear(); search(); field.focus(); } }, icon("close"));
  const submit = h("button", { type: "submit", class: "iconbtn small search-go", "aria-label": "Search", title: "Search" }, icon("search"));
  function syncClear() { clear.hidden = !draft && !state.q; }
  syncClear();
  const search = () => { state.q = draft.trim(); syncClear(); config.onChange(); };

  // The filter chips: checkboxes that look like small pills, applied the moment they are changed.
  const chipUpdates = [];
  const chip = (type, name, text, isOn, change) => {
    const input = h("input", { type, name, class: "chip-input", onchange: change });
    const mark = h("span", { class: "chip-mark", "aria-hidden": "true" });
    const label = h("label", { class: "chip" }, input, mark, text);
    chipUpdates.push(() => {
      const on = isOn();
      input.checked = on;
      label.classList.toggle("on", on);
      mark.textContent = type === "checkbox" ? (on ? "☑" : "☐") : "";
    });
    return label;
  };
  const changed = () => { syncChips(); config.onChange(); };
  const groups = filters.map((filter) => {
    if (filter.kind === "period") return periodGroup(filter);
    const options = filter.kind === "archive" ? ARCHIVE_OPTIONS : filter.options;
    return h("div", { class: "chip-group", role: "group", "aria-label": filter.label || "Show" },
      options.map(([value, text]) => chip("checkbox", filter.key, text, () => state.filters[filter.key].includes(value), () => {
        state.filters[filter.key] = toggleChip(filter, state.filters[filter.key], value);
        changed();
      })));
  });
  // The period: exclusive presets, and Custom… that opens a small dialog for the range.
  function periodGroup(filter) {
    const value = () => state.filters[filter.key];
    const preset = PERIOD_PRESETS.map(([key, text]) => chip("radio", filter.key, text, () => value().preset === key, () => { state.filters[filter.key] = { preset: key, from: "", to: "" }; closeCustom(); changed(); }));
    const from = h("input", { type: "datetime-local", name: "period-from", "aria-label": "From" });
    const to = h("input", { type: "datetime-local", name: "period-to", "aria-label": "To" });
    const apply = h("button", { type: "submit", class: "btn primary small" }, "Apply");
    const dialog = h("form", { class: "chip-popover", role: "dialog", "aria-label": "Custom period", hidden: true,
      onsubmit: (e) => { e.preventDefault(); if (!from.value && !to.value) return; state.filters[filter.key] = { preset: "custom", from: from.value, to: to.value }; closeCustom(); changed(); } },
      h("label", { class: "chip-pop-field" }, h("span", null, "From"), from), h("label", { class: "chip-pop-field" }, h("span", null, "To"), to), apply);
    const custom = h("button", { type: "button", class: "chip chip-button", "aria-haspopup": "dialog", "aria-expanded": "false", onclick: () => (dialog.hidden ? openCustom() : closeCustom()) }, "Custom… ▾");
    chipUpdates.push(() => custom.classList.toggle("on", value().preset === "custom"));
    const outside = (e) => { if (!dialog.contains(e.target) && !custom.contains(e.target)) closeCustom(); };
    const escape = (e) => { if (e.key === "Escape") { e.stopPropagation(); closeCustom(true); } };
    function openCustom() {
      from.value = value().from || ""; to.value = value().to || "";
      dialog.hidden = false; custom.setAttribute("aria-expanded", "true");
      document.addEventListener("pointerdown", outside, true); document.addEventListener("keydown", escape, true);
      from.focus();
    }
    function closeCustom(refocus = false) {
      if (dialog.hidden) return;
      dialog.hidden = true; custom.setAttribute("aria-expanded", "false");
      document.removeEventListener("pointerdown", outside, true); document.removeEventListener("keydown", escape, true);
      if (refocus) custom.focus();
    }
    return h("div", { class: "chip-group chip-period", role: "radiogroup", "aria-label": filter.label || "Period" }, preset, custom, dialog);
  }
  const reset = h("button", { type: "button", class: "linkbtn chip-reset", onclick: () => {
    for (const filter of config.filters || []) state.filters[filter.key] = initialFilter(filter);
    changed();
  } }, "Reset");
  function syncChips() {
    chipUpdates.forEach((update) => update());
    reset.hidden = filters.every((filter) => isInitial(filter, state.filters[filter.key]));
  }
  const chips = h("div", { class: "filter-chips" }, ...groups, reset);
  chips.hidden = !filters.length;
  syncChips();

  const toolbar = h("form", { class: "data-toolbar", role: "search", onsubmit: (e) => { e.preventDefault(); search(); } },
    h("div", { class: "data-search-box" }, submit, field, clear), ...(config.actions || []));
  const bar = h("div", { class: "data-bar" }, toolbar, chips);

  return { el: bar, sync: () => { draft = state.q || ""; field.value = draft; syncClear(); syncChips(); }, focusSearch: () => field.focus() };
}
