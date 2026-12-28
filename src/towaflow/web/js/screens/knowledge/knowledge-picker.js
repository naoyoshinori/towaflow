import { api } from "../../core/api.js";
import { h, icon, iconButton, openDialog, toast } from "../../ui/dom.js";
import { typeLabel } from "./knowledge-modal.js";
import { plainExcerpt } from "./knowledge.js";

const INSTRUCTION_TYPES = ["instruction", "preset"];
const TYPE_FILTERS = [
  ["instruction", "Instruction"],
  ["preset", "Preset"],
];
const SEARCH_DEBOUNCE_MS = 180;

// Dedicated Instruction picker modal shared by Chat Composer and Preset Form.
// Frontend filters Knowledge to Instruction and Preset items; supports multi-select in exact
// selection order up to `max` total items (including `addedIds`).
// `onPick(items)` receives the full Knowledge items ({ id, title, content, type }) in selection order.
/**
 * @param {{
 *   onPick: (items: any[]) => void,
 *   addedIds?: number[],
 *   max?: number,
 * }} opts
 */
export function openInstructionPicker({ onPick, addedIds = [], max = 3 }) {
  const addedSet = new Set(addedIds);
  /** @type {number[]} */
  const selectedIds = [];
  /** @type {Set<string>} */
  const activeTypes = new Set();
  let q = "";
  /** @type {any[]} */
  let items = [];
  let activeIndex = -1;
  let seq = 0;
  let submitting = false;
  /** @type {ReturnType<typeof setTimeout> | null} */
  let debounceTimer = null;

  const clearDebounce = () => {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  };

  const modal = openDialog({
    className: "panel dialog kpick-dialog",
    ariaLabel: "Select instructions",
    onClose: clearDebounce,
  });

  const searchInput = /** @type {HTMLInputElement} */ (h("input", {
    type: "search",
    class: "data-search",
    placeholder: "Search title and content",
    "aria-label": "Search title and content",
    autocomplete: "off",
  }));

  const searchBtn = iconButton("search", "Search", () => runSearchNow(), { class: "small search-go" });
  const clearBtn = iconButton("close", "Clear search", () => {
    searchInput.value = "";
    clearBtn.hidden = true;
    runSearchNow();
    searchInput.focus();
  }, { class: "small search-clear" });
  clearBtn.hidden = true;

  const searchBox = h("div", { class: "data-search-box" }, searchBtn, searchInput, clearBtn);

  // Standard TowaFlow checkbox filter chips: none checked = all Instruction & Preset items.
  const chipControls = TYPE_FILTERS.map(([value, label]) => {
    const input = /** @type {HTMLInputElement} */ (h("input", {
      type: "checkbox",
      name: "type",
      class: "chip-input",
      onchange: () => {
        if (input.checked) activeTypes.add(value);
        else activeTypes.delete(value);
        syncChips();
        load();
      },
    }));
    const mark = h("span", { class: "chip-mark", "aria-hidden": "true" }, "☐");
    const chip = h("label", { class: "chip" }, input, mark, label);
    return { value, input, mark, chip };
  });

  const syncChips = () => {
    for (const { value, input, mark, chip } of chipControls) {
      const on = activeTypes.has(value);
      input.checked = on;
      chip.classList.toggle("on", on);
      mark.textContent = on ? "☑" : "☐";
    }
  };

  const filterChips = h("div", { class: "filter-chips" },
    h("div", { class: "chip-group", role: "group", "aria-label": "Filter by type" },
      ...chipControls.map((c) => c.chip)),
  );

  const list = h("div", {
    class: "kpick-list",
    role: "listbox",
    "aria-multiselectable": "true",
    "aria-label": "Instructions",
  });

  const countEl = h("span", { class: "kpick-count", "data-testid": "kpick-count" });
  const cancelBtn = /** @type {HTMLButtonElement} */ (h("button", {
    type: "button",
    class: "btn flat",
    onclick: modal.close,
  }, "Cancel"));
  const addBtn = /** @type {HTMLButtonElement} */ (h("button", {
    type: "button",
    class: "btn primary",
    "data-testid": "kpick-add",
    disabled: true,
    onclick: () => submit(),
  }, "Add"));

  const updateFooter = () => {
    const total = addedSet.size + selectedIds.length;
    countEl.textContent = `${total} / ${max}`;
    addBtn.disabled = selectedIds.length === 0 || submitting;
  };

  const isItemDisabled = (id) => {
    if (addedSet.has(id)) return true;
    if (selectedIds.includes(id)) return false;
    return addedSet.size + selectedIds.length >= max;
  };

  const toggleItem = (item) => {
    if (!item || submitting || addedSet.has(item.id)) return;
    const pos = selectedIds.indexOf(item.id);
    if (pos >= 0) {
      selectedIds.splice(pos, 1);
    } else {
      if (addedSet.size + selectedIds.length >= max) return;
      selectedIds.push(item.id);
    }
    paintList();
    updateFooter();
  };

  const scrollActiveIntoView = () => {
    const active = list.children[activeIndex];
    if (active instanceof HTMLElement) active.scrollIntoView({ block: "nearest" });
  };

  const paintList = () => {
    if (!items.length) {
      activeIndex = -1;
      list.replaceChildren(
        h("p", { class: "kpick-empty muted" }, q ? "No matching instructions." : "No instructions available yet."),
      );
      return;
    }
    if (activeIndex >= items.length) activeIndex = items.length - 1;
    const nodes = items.map((item, idx) => {
      const isAdded = addedSet.has(item.id);
      const orderIdx = selectedIds.indexOf(item.id);
      const isSelected = orderIdx >= 0;
      const disabled = isItemDisabled(item.id);
      const excerpt = plainExcerpt(item.excerpt);

      const mark = isAdded
        ? h("span", { class: "kpick-mark is-added", "data-testid": "kpick-added", "aria-hidden": "true" }, icon("check"))
        : isSelected
          ? h("span", { class: "kpick-badge", "data-testid": "kpick-order" }, String(orderIdx + 1))
          : h("span", { class: "kpick-circle", "aria-hidden": "true" });

      const head = h("span", { class: "kpick-head" },
        h("span", { class: "kpick-title" }, item.title),
        h("span", { class: "kpick-type" }, typeLabel(item.type)),
      );

      const main = h("span", { class: "kpick-main" },
        head,
        excerpt ? h("span", { class: "kpick-excerpt" }, excerpt) : null,
      );

      const cls = [
        "kpick-row",
        isSelected ? "is-selected" : "",
        isAdded ? "is-added" : "",
        idx === activeIndex ? "is-active" : "",
      ].filter(Boolean).join(" ");

      return h("button", {
        type: "button",
        class: cls,
        role: "option",
        "aria-selected": String(isSelected || isAdded),
        disabled,
        onclick: () => {
          activeIndex = idx;
          toggleItem(item);
        },
      }, mark, main);
    });
    list.replaceChildren(...nodes);
  };

  const load = async () => {
    const mine = ++seq;
    const params = new URLSearchParams({ archive: "active", limit: "30" });
    const types = activeTypes.size ? [...activeTypes] : INSTRUCTION_TYPES;
    for (const type of types) params.append("type", type);
    if (q) params.set("q", q);
    try {
      const res = await api("GET", `/knowledge?${params}`);
      if (mine !== seq) return;
      items = res.items || [];
      activeIndex = items.length ? 0 : -1;
      paintList();
    } catch (error) {
      if (mine === seq) toast(error.message, true);
    }
  };

  const runSearchNow = () => {
    clearDebounce();
    q = searchInput.value.trim();
    load();
  };

  const submit = async () => {
    if (!selectedIds.length || submitting) return;
    submitting = true;
    updateFooter();
    const ids = [...selectedIds];
    try {
      const fullItems = await Promise.all(ids.map((id) => api("GET", `/knowledge/${id}`)));
      modal.close();
      onPick(fullItems);
    } catch (error) {
      submitting = false;
      updateFooter();
      toast(error.message, true);
    }
  };

  searchInput.addEventListener("input", () => {
    clearBtn.hidden = !searchInput.value;
    clearDebounce();
    debounceTimer = setTimeout(() => {
      debounceTimer = null;
      const next = searchInput.value.trim();
      if (next !== q) {
        q = next;
        load();
      }
    }, SEARCH_DEBOUNCE_MS);
  });

  modal.dialog.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      if (selectedIds.length > 0 && !submitting) {
        e.preventDefault();
        submit();
      }
      return;
    }
    if (e.key === "ArrowDown") {
      if (!items.length) return;
      e.preventDefault();
      activeIndex = activeIndex < items.length - 1 ? activeIndex + 1 : 0;
      paintList();
      scrollActiveIntoView();
      return;
    }
    if (e.key === "ArrowUp") {
      if (!items.length) return;
      e.preventDefault();
      activeIndex = activeIndex > 0 ? activeIndex - 1 : items.length - 1;
      paintList();
      scrollActiveIntoView();
      return;
    }
    if (e.key === "Enter" && document.activeElement === searchInput) {
      e.preventDefault();
      const draft = searchInput.value.trim();
      if (draft !== q) {
        runSearchNow();
      } else if (activeIndex >= 0 && activeIndex < items.length) {
        toggleItem(items[activeIndex]);
      }
    }
  });

  modal.dialog.append(
    h("header", { class: "kpick-header" },
      h("h2", { class: "kpick-heading" }, "Select instructions")),
    h("div", { class: "panel-body kpick-body" },
      h("div", { class: "kpick-controls" }, searchBox, filterChips),
      list),
    h("footer", { class: "kpick-footer" },
      countEl,
      h("div", { class: "kpick-footer-right" }, cancelBtn, addBtn)),
  );

  syncChips();
  updateFooter();
  modal.mount();
  searchInput.focus();
  load();
  return modal.close;
}
