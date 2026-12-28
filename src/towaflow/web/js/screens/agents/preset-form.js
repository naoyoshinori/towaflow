import { api, attempt } from "../../core/api.js";
import { toolMenuItems } from "../chat/chat-composer.js";
import { confirmDialog, h, icon, iconButton, openChipMenu, toast } from "../../ui/dom.js";
import { buildContextAddRow, buildContextRowHead } from "../../ui/context-list.js";
import { openKnowledgeModal } from "../knowledge/knowledge-modal.js";
import { openInstructionPicker } from "../knowledge/knowledge-picker.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { invalidatePresetsCache } from "../../core/presets.js";
import { bindFormActions, createFormGuard, formActions } from "../../ui/form.js";
import { can } from "../../core/state.js";

const MAX_PRESET_INSTRUCTIONS = 3;
const agentConfigNames = (a) => (a?.type === "acp" ? (a.config?.configs ? a.config.configs.map((c) => c.name) : (a.config_names || [])) : []);

// The Agent Preset form, drawn in the center panel (Create and Edit): Name, Agent, and up to 3 stacked Instructions
// (sharing the composer/history `.context-list` layout) with modal-based Knowledge editing and creation.
// `current` is the saved Preset or null. `onSaved(saved)` runs after a save (the page then stays open as the Edit form
// of the Preset). Returns `{ el, isDirty }`.
/** @param {any} current @param {{ agents?: any[], onSaved?: (saved: any) => void }} [opts] */
export function presetForm(current, { agents = [], onSaved = () => {} } = {}) {
  const resolveSelection = (src) => {
    const tool = src?.agent_tool?.name || "";
    let config = src?.agent_config_name || "";
    if (tool) {
      const names = agentConfigNames(agents.find((a) => a.name === tool) || null);
      if (!names.length) config = "";
      else if (!names.includes(config)) config = names[0];
    } else {
      config = "";
    }
    return { tool, config };
  };

  const nameInput = h("input", { id: "pm-name", type: "text", placeholder: "e.g. Task Agent", value: current?.name || "" });

  let { tool: selectedTool, config: selectedConfig } = resolveSelection(current);
  const toolConfigLabel = h("span", { class: "form-select-label" });
  const toolConfigBtn = h("button", {
    id: "pm-tool-config",
    type: "button",
    class: "form-select-btn",
    "aria-haspopup": "menu",
    onclick: () => openChipMenu(toolConfigBtn, toolMenuItems({
      agents,
      current: { tool: selectedTool, config: selectedConfig },
      onPick: (tool, config) => {
        selectedTool = tool;
        selectedConfig = config;
        paintToolConfig();
        guard.sync();
      },
    }), { label: "Agent" }),
  }, toolConfigLabel, icon("chevron"));
  const paintToolConfig = () => {
    if (!selectedTool) {
      toolConfigLabel.textContent = "No Agent";
      toolConfigLabel.classList.add("is-empty");
      return;
    }
    const found = agents.find((a) => a.name === selectedTool) || null;
    const baseName = found?.display_name || selectedTool;
    const names = agentConfigNames(found);
    toolConfigLabel.textContent = names.length ? `${baseName} ${names.includes(selectedConfig) ? selectedConfig : names[0]}` : baseName;
    toolConfigLabel.classList.remove("is-empty");
  };
  paintToolConfig();

  /** @type {Array<{ id: number, title: string, content: string | null }>} */
  const rows = current?.prompt_knowledges?.length
    ? current.prompt_knowledges.slice(0, MAX_PRESET_INSTRUCTIONS).map((k) => ({ id: k.id, title: k.title, content: k.content ?? null }))
    : [];
  let savedRows = rows.map((r) => ({ ...r }));
  /** @type {number | null} */
  let expandedIndex = null;
  let fetchSeq = 0;

  const countLabel = h("span", { class: "preset-inst-count", "data-testid": "preset-inst-count" });
  const instList = h("div", { class: "context-list context-list--flat preset-inst-list", "data-testid": "preset-instructions" });

  const addKnowledgeRows = (items) => {
    const list = Array.isArray(items) ? items : [items];
    let changed = false;
    for (const full of list) {
      if (!full || rows.length >= MAX_PRESET_INSTRUCTIONS) break;
      if (rows.some((r) => r.id === full.id)) continue;
      rows.push({ id: full.id, title: full.title || `Instruction #${full.id}`, content: full.content ?? "" });
      changed = true;
    }
    if (changed) {
      paintInstructions();
      guard.sync();
    }
  };

  const removeRowByIndex = (idx) => {
    rows.splice(idx, 1);
    if (expandedIndex === idx) expandedIndex = null;
    else if (expandedIndex !== null && expandedIndex > idx) expandedIndex -= 1;
    paintInstructions();
    guard.sync();
  };

  const removeRowById = (id) => {
    const idx = rows.findIndex((r) => r.id === id);
    if (idx >= 0) removeRowByIndex(idx);
  };

  const toggleRow = (idx) => {
    expandedIndex = expandedIndex === idx ? null : idx;
    paintInstructions();
  };

  const openPickerForAdd = () => {
    if (!can("viewer", null) || rows.length >= MAX_PRESET_INSTRUCTIONS) return;
    openInstructionPicker({
      addedIds: rows.map((r) => r.id),
      max: MAX_PRESET_INSTRUCTIONS,
      onPick: (items) => addKnowledgeRows(items),
    });
  };

  const openEditRow = (item) => {
    if (!can("user", null)) return;
    openKnowledgeModal({
      id: item.id,
      edit: true,
      onChanged: (saved) => {
        if (!saved) return;
        invalidatePresetsCache();
        const found = rows.find((r) => r.id === saved.id);
        if (found) {
          found.title = saved.title || found.title;
          if (saved.content !== undefined) found.content = saved.content;
          paintInstructions();
        }
        const savedFound = savedRows.find((r) => r.id === saved.id);
        if (savedFound) {
          savedFound.title = saved.title || savedFound.title;
          if (saved.content !== undefined) savedFound.content = saved.content;
        }
      },
      onDeleted: (deleted) => {
        if (!deleted) return;
        invalidatePresetsCache();
        savedRows = savedRows.filter((r) => r.id !== deleted.id);
        removeRowById(deleted.id);
      },
    });
  };

  function paintInstructions() {
    countLabel.textContent = `(${rows.length} / ${MAX_PRESET_INSTRUCTIONS})`;
    if (expandedIndex !== null && expandedIndex >= rows.length) expandedIndex = null;

    const nodes = rows.map((item, idx) => {
      const isOpen = expandedIndex === idx;
      const editBtn = iconButton("edit", `Edit ${item.title || "Knowledge"}`, () => openEditRow(item), {
        class: "small context-action",
        disabled: !can("user", null),
      });
      const removeBtn = iconButton("trash", `Remove ${item.title || "Instruction"}`, () => removeRowByIndex(idx), {
        class: "small context-action is-remove",
      });
      const { head } = buildContextRowHead({
        title: item.title || `Instruction #${item.id}`,
        open: isOpen,
        titleTestId: "preset-inst-title",
        onToggle: () => toggleRow(idx),
        actions: [editBtn, removeBtn],
      });
      const rowEl = h("div", {
        class: "context-row" + (isOpen ? " is-open" : ""),
        "data-testid": "preset-inst-row",
        "data-index": String(idx),
      }, head);

      if (isOpen) {
        const card = h("div", { class: "context-preview-card md" });
        const body = h("div", { class: "context-body", "data-testid": "preset-inst-body" }, card);
        if (item.content !== null && item.content !== undefined) {
          card.replaceChildren(renderMarkdown(item.content || ""));
        } else {
          card.replaceChildren(h("p", { class: "meta" }, "Loading…"));
          if (can("viewer", null)) {
            const mine = ++fetchSeq;
            const targetId = item.id;
            attempt(() => api("GET", `/knowledge/${targetId}`)).then((full) => {
              if (mine !== fetchSeq) return;
              const found = rows.find((r) => r.id === targetId);
              if (!found) return;
              if (!full) {
                if (rows[expandedIndex]?.id === targetId) card.replaceChildren(h("p", { class: "meta" }, "Could not load instruction content."));
                return;
              }
              found.content = full.content || "";
              if (rows[expandedIndex]?.id === targetId) card.replaceChildren(renderMarkdown(found.content));
            });
          }
        }
        rowEl.append(body);
      }

      return rowEl;
    });

    if (rows.length < MAX_PRESET_INSTRUCTIONS) {
      nodes.push(buildContextAddRow({
        disabled: !can("viewer", null),
        testId: "preset-inst-add",
        hasPopup: "dialog",
        onClick: () => openPickerForAdd(),
      }));
    }

    instList.replaceChildren(...nodes);
  }
  paintInstructions();

  const currentIds = () => rows.map((r) => r.id);
  const guard = createFormGuard(() => JSON.stringify([nameInput.value, selectedTool, selectedConfig, currentIds()]));

  const reset = () => {
    nameInput.value = current?.name || "";
    ({ tool: selectedTool, config: selectedConfig } = resolveSelection(current));
    rows.splice(0, rows.length, ...savedRows.map((r) => ({ ...r })));
    expandedIndex = null;
    paintToolConfig();
    paintInstructions();
    guard.sync();
  };
  const cancel = () => {
    if (!guard.isDirty()) return;
    confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
  };

  const cancelBtn = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "btn", onclick: cancel }, "Cancel"));
  const saveBtn = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "btn primary", onclick: () => guard.run(async () => {
    const name = nameInput.value.trim();
    if (!name) { toast("Preset name is required.", true); nameInput.focus(); return; }
    const payload = {
      name,
      agent_tool_name: selectedTool || null,
      agent_config_name: selectedTool && selectedConfig ? selectedConfig : null,
      prompt_knowledge_ids: currentIds(),
    };
    const done = await attempt(() => (current ? api("PATCH", `/agent-presets/${current.id}`, payload) : api("POST", "/agent-presets", payload)));
    if (!done) return;
    invalidatePresetsCache();
    toast("Preset saved");
    current = done;
    nameInput.value = done.name || "";
    ({ tool: selectedTool, config: selectedConfig } = resolveSelection(done));
    savedRows = rows.map((r) => ({ ...r }));
    paintToolConfig();
    guard.markSaved();
    onSaved(done);
  }) }, "Save"));

  const el = h("div", { class: "preset-form" },
    h("div", { class: "field" }, h("label", { for: "pm-name" }, "Name"), nameInput),
    h("div", { class: "field" }, h("label", { for: "pm-tool-config" }, "Agent"), toolConfigBtn),
    h("div", { class: "field preset-inst-field" },
      h("div", { class: "field-head" },
        h("span", { class: "nm" }, "Instructions", countLabel)),
      instList),
    formActions(saveBtn, cancelBtn));
  bindFormActions(guard, el, { save: saveBtn, cancel: cancelBtn });
  return { el, isDirty: guard.isDirty };
}
