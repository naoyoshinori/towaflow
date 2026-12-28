import { api, attempt } from "../../core/api.js";
import { getKnowledge } from "../../core/api-client.js";
import { agentsRoute, navigate } from "../../core/router.js";
import { closePopup, h, icon, iconButton, openChipMenu } from "../../ui/dom.js";
import { buildContextAddRow, buildContextRowHead } from "../../ui/context-list.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { composerBox, setupComposerInput } from "./conversation.js";
import { openInstructionPicker } from "../knowledge/knowledge-picker.js";
import { can } from "../../core/state.js";
import {
  isInstructionRowSet,
  MAX_INSTRUCTION_ROWS,
  normalizeInstructionRows,
} from "./chat-drafts.js";
import {
  agentConfigNames,
  buildTemplates,
  configMenuItems,
  jobToolConfigText,
  presetInstructionRows,
  templateForKnowledgeId,
  toolMenuItems,
} from "./chat-composer-logic.js";

export {
  agentConfigNames,
  buildTemplates,
  configMenuItems,
  jobToolConfigText,
  presetInstructionRows,
  templateForKnowledgeId,
  toolMenuItems,
};

// The integrated composer card shared by New Chat, Chat, Queue's Chat tab and Run History:
// Instruction rows + "+ Add instruction" at top, textarea in the middle, toolbar (+ / Preset / Agent / Send) at the bottom.

export const CONTROLS = ["attach", "preset", "toolConfig"];

// ---- menus ----------------------------------------------------------------------------------------------

export function presetMenuItems({ presets, selectedId = null, onPick }) {
  if (presets.length) {
    return [
      ...presets.map((p) => ({ text: p.name, current: p.id === selectedId, onclick: () => onPick(p) })),
      { text: "No Preset", dividerBefore: true, current: !selectedId, onclick: () => onPick(null) },
    ];
  }
  return [
    { text: "No Presets yet", disabled: true },
    ...(can("user", null) ? [{ text: "Create a Preset…", dividerBefore: true, onclick: () => { navigate(agentsRoute("presets", "new")); } }] : []),
  ];
}

// ---- Instructions ---------------------------------------------------------------------------------------

export const fetchInstructionItems = () => (can("viewer", null) ? api("GET", "/knowledge?type=instruction&type=preset&limit=100").catch(() => null) : Promise.resolve(null));



// The body of a message with 0..3 chosen Instructions attached (lazy-loading content from Knowledge when needed).
/**
 * @param {string} text
 * @param {any} chosenRows
 * @returns {Promise<import("../../core/api-client.js").ChatMessageCreate>}
 */
export async function messageBody(text, chosenRows) {
  const list = Array.isArray(chosenRows) ? chosenRows : (chosenRows ? [chosenRows] : []);
  const instructions = [];
  for (const row of list) {
    if (!isInstructionRowSet(row)) continue;
    let content = typeof row.content === "string" ? row.content.trim() : "";
    if (!content && row.knowledgeId) {
      const full = await attempt(() => getKnowledge(row.knowledgeId));
      content = (full?.content || "").trim();
    }
    if (!content) continue;
    const title = typeof row.title === "string" ? row.title.trim() : "";
    instructions.push(title ? `${title}\n\n${content}` : content);
    if (instructions.length >= MAX_INSTRUCTION_ROWS) break;
  }
  return instructions.length
    ? { role: "user", content: text, instructions }
    : { role: "user", content: text };
}

// ---- the composer ---------------------------------------------------------------------------------------

/**
 * @param {object} options
 * @param {string} [options.inputLabel] the box's accessible name
 * @param {string} [options.placeholder]
 * @param {boolean} [options.autofocus]
 * @param {boolean} [options.disabled] the box starts closed
 * @param {boolean} [options.off] the frame is greyed out (no reply is expected)
 * @param {boolean} [options.requireInput] disable Send while input is empty (when not bound externally)
 * @param {HTMLElement[]} [options.tools] buttons before Send, inside the toolbar
 * @param {() => void} [options.onSend] the Send button
 * @param {() => void} [options.onSubmit] Ctrl+Enter (the Send button's action when not given)
 * @param {{ toolConfig?: () => object[], preset?: () => object[] }} [options.menus] the items of each menu, read when it opens
 */
export function createChatComposer({ inputLabel = "Message to the agent", placeholder = "", autofocus = false, disabled = false, off = false, requireInput = true, tools = [], onSend = null, onSubmit = onSend, menus = {} } = {}) {
  const input = h("textarea", { rows: "1", "aria-label": inputLabel, placeholder, autofocus, disabled });
  const resizeInput = setupComposerInput(input);
  const send = iconButton("send", "Send (Ctrl+Enter)", () => onSend?.(), { class: "primary composer-send" });

  let sendLocked = Boolean(disabled);
  const syncSend = () => {
    send.disabled = sendLocked || (requireInput && !input.value.trim());
  };
  const resize = () => {
    resizeInput();
    syncSend();
  };

  // Instruction area (0..3 active instruction rows + "+ Add instruction" trigger while under max) at the top of `.composer`.
  const instContainer = h("div", { class: "context-list context-list--flat composer-instructions", "data-testid": "composer-instructions", hidden: true });

  let instVisible = false;
  let instDisabled = false;
  /** @type {any[]} */
  let instRows = [];
  /** @type {number | null} */
  let expandedIndex = null;
  /** @type {"preview" | "edit"} */
  let expandedMode = "preview";
  /** @type {((rows: any[], opts: { manual?: boolean, silent?: boolean }) => void) | null} */
  let onInstChange = null;
  let fetchSeq = 0;

  const ensureRowContent = (row, idx, onLoaded) => {
    if (row.content !== null && row.content !== undefined) {
      onLoaded();
      return;
    }
    if (!row.knowledgeId) {
      row.content = "";
      onLoaded();
      return;
    }
    const mine = ++fetchSeq;
    const targetId = row.knowledgeId;
    attempt(() => api("GET", `/knowledge/${row.knowledgeId}`)).then((full) => {
      if (mine !== fetchSeq) return;
      if (instRows[idx]?.knowledgeId !== targetId) return;
      if (!full) {
        onLoaded(false);
        return;
      }
      instRows[idx].content = (full.content || "").trim();
      onLoaded(true);
    });
  };

  const addKnowledgeRows = (items) => {
    const list = Array.isArray(items) ? items : [items];
    const existing = new Set(
      instRows.filter((r) => typeof r.knowledgeId === "number").map((r) => r.knowledgeId),
    );
    let changed = false;
    for (const full of list) {
      if (!full || instRows.length >= MAX_INSTRUCTION_ROWS) break;
      if (typeof full.id === "number" && existing.has(full.id)) continue;
      if (typeof full.id === "number") existing.add(full.id);
      instRows = [
        ...instRows,
        {
          title: full.title || `Knowledge #${full.id}`,
          content: (full.content || "").trim(),
          knowledgeId: full.id,
        },
      ];
      changed = true;
    }
    if (!changed) return;
    onInstChange?.(instRows, { manual: true });
    renderInstructions();
  };

  const toggleRow = (idx, mode) => {
    if (instDisabled || !isInstructionRowSet(instRows[idx])) return;
    if (expandedIndex === idx && (!mode || expandedMode === mode)) {
      expandedIndex = null;
    } else {
      expandedIndex = idx;
      expandedMode = mode || "preview";
    }
    renderInstructions();
  };

  const openPickerForAdd = () => {
    if (instDisabled || !can("viewer", null) || instRows.length >= MAX_INSTRUCTION_ROWS) return;
    const addedIds = instRows
      .filter((r) => typeof r.knowledgeId === "number")
      .map((r) => r.knowledgeId);
    openInstructionPicker({
      addedIds,
      max: MAX_INSTRUCTION_ROWS,
      onPick: (items) => addKnowledgeRows(items),
    });
  };

  const handleAddContext = async (anchor, positionAnchor = null) => {
    if (instDisabled || !can("viewer", null) || instRows.length >= MAX_INSTRUCTION_ROWS) return;
    if (anchor.getAttribute("aria-expanded") === "true") {
      closePopup();
      return;
    }
    const res = await attempt(() => api("GET", "/knowledge?favorite=true&type=instruction&type=preset&archive=active&limit=50"));
    if (!anchor.isConnected) return;
    const favorites = res?.items || [];
    if (!favorites.length) {
      openPickerForAdd();
      return;
    }
    const addedIds = new Set(
      instRows.filter((r) => typeof r.knowledgeId === "number").map((r) => r.knowledgeId),
    );
    const menuItems = [
      ...favorites.map((item) => {
        const added = addedIds.has(item.id);
        return {
          text: item.title,
          current: added,
          disabled: added,
          onclick: async () => {
            const full = await attempt(() => api("GET", `/knowledge/${item.id}`));
            if (full) addKnowledgeRows(full);
          },
        };
      }),
      {
        text: "Search instructions…",
        icon: "search",
        dividerBefore: true,
        onclick: () => openPickerForAdd(),
      },
    ];
    openChipMenu(anchor, menuItems, { positionAnchor });
  };

  const removeRow = (idx) => {
    if (instDisabled) return;
    instRows = instRows.filter((_, i) => i !== idx);
    if (expandedIndex === idx) expandedIndex = null;
    else if (expandedIndex !== null && expandedIndex > idx) expandedIndex -= 1;
    onInstChange?.(instRows, { manual: true });
    renderInstructions();
  };

  const renderInstructions = () => {
    instContainer.hidden = !instVisible;
    if (!instVisible) {
      instContainer.replaceChildren();
      return;
    }
    if (expandedIndex !== null && (expandedIndex >= instRows.length || !isInstructionRowSet(instRows[expandedIndex]))) {
      expandedIndex = null;
    }
    const nodes = instRows.map((row, idx) => {
      const isOpen = expandedIndex === idx;
      const isPreview = isOpen && expandedMode === "preview";
      const isEdit = isOpen && expandedMode === "edit";

      const previewBtn = iconButton("eye", "Preview Instruction", () => toggleRow(idx, "preview"), {
        class: "small context-action" + (isPreview ? " is-active" : ""),
        disabled: instDisabled,
      });
      previewBtn.setAttribute("aria-pressed", String(isPreview));
      const editBtn = iconButton("edit", "Edit Instruction", () => toggleRow(idx, "edit"), {
        class: "small context-action" + (isEdit ? " is-active" : ""),
        disabled: instDisabled,
      });
      editBtn.setAttribute("aria-pressed", String(isEdit));
      const removeBtn = iconButton("trash", "Remove Instruction", () => removeRow(idx), {
        class: "small context-action is-remove",
        disabled: instDisabled,
      });
      const { head } = buildContextRowHead({
        title: row.title || "Instruction",
        open: isOpen,
        disabled: instDisabled,
        titleTestId: "composer-instructions-title",
        onToggle: () => toggleRow(idx, null),
        actions: [previewBtn, editBtn, removeBtn],
      });
      const rowEl = h("div", {
        class: "context-row" + (isOpen ? " is-open" : ""),
        "data-testid": "composer-instructions-row",
        "data-index": String(idx),
      }, head);

      if (isOpen) {
        if (isPreview) {
          const card = h("div", { class: "context-preview-card md", "data-testid": "context-preview-card" });
          const body = h("div", { class: "context-body", "data-testid": "composer-instructions-body" }, card);
          if (row.content !== null && row.content !== undefined) {
            card.replaceChildren(renderMarkdown(row.content || ""));
          } else {
            card.replaceChildren(h("p", { class: "meta" }, "Loading…"));
            ensureRowContent(row, idx, (ok = true) => {
              if (!ok) { card.replaceChildren(h("p", { class: "meta" }, "Could not load instruction content.")); return; }
              card.replaceChildren(renderMarkdown(instRows[idx]?.content || ""));
            });
          }
          rowEl.append(body);
        } else if (isEdit) {
          const body = h("div", { class: "context-body is-editing", "data-testid": "composer-instructions-body" });
          const mountEditor = () => {
            const editor = /** @type {HTMLTextAreaElement} */ (h("textarea", {
              class: "context-editor",
              "aria-label": "Instruction content",
              rows: "1",
              disabled: instDisabled,
            }));
            const autoResize = () => {
              editor.style.height = "auto";
              editor.style.height = `${editor.scrollHeight}px`;
            };
            editor.value = instRows[idx]?.content || "";
            editor.addEventListener("input", () => {
              autoResize();
              if (!instRows[idx]) return;
              instRows[idx].content = editor.value;
              instRows[idx].knowledgeId = null;
              onInstChange?.(instRows, { manual: true, silent: true });
            });
            body.replaceChildren(editor);
            requestAnimationFrame(() => {
              autoResize();
              editor.focus({ preventScroll: true });
            });
          };
          if (row.content !== null && row.content !== undefined) {
            mountEditor();
          } else {
            body.replaceChildren(h("p", { class: "meta" }, "Loading…"));
            ensureRowContent(row, idx, (ok = true) => {
              if (!ok) { body.replaceChildren(h("p", { class: "meta" }, "Could not load instruction content.")); return; }
              mountEditor();
            });
          }
          rowEl.append(body);
        }
      }

      return rowEl;
    });

    if (instRows.length < MAX_INSTRUCTION_ROWS) {
      nodes.push(buildContextAddRow({
        disabled: instDisabled || !can("viewer", null),
        testId: "composer-add-context",
        onClick: (addBtn, addInner) => handleAddContext(addBtn, addInner),
      }));
    }

    instContainer.replaceChildren(...nodes);
  };

  const toggled = (button, items) => {
    if (button.getAttribute("aria-expanded") === "true") closePopup();
    else openChipMenu(button, items());
  };
  const els = {};
  const chip = (key, aria, cls, title, labelEl, items) => h("button", {
    type: "button", class: `agent-chip ${cls}`, "aria-label": aria, ...(title ? { title } : {}), "aria-haspopup": "menu", "aria-expanded": "false",
    onclick: () => toggled(els[key], items),
  }, labelEl, icon("chevron"));

  const toolLabel = h("span", { class: "agent-chip-label" }, "No Agent");
  const presetLabel = h("span", { class: "agent-chip-label" }, "Preset");
  els.attach = h("button", { type: "button", class: "iconbtn small composer-attach", "aria-label": "Add attachment", title: "Attach", "aria-haspopup": "menu", "aria-expanded": "false",
    onclick: () => toggled(els.attach, () => [{ text: "Upload file", disabled: true, meta: "Soon" }]) }, icon("plus"));
  els.preset = chip("preset", "Preset", "agent-chip--preset", "Preset", presetLabel, () => menus.preset?.() || []);
  els.toolConfig = chip("toolConfig", "Agent", "agent-chip--tool", "", toolLabel, () => menus.toolConfig?.() || []);

  input.addEventListener("input", () => { syncSend(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); onSubmit?.(); }
  });
  syncSend();

  const element = composerBox({ input, send, tools, agent: CONTROLS.map((name) => els[name]), off, header: instContainer });

  return {
    element, input, send, resize, syncSend,
    controls: els,
    setSendLocked(locked) {
      sendLocked = Boolean(locked);
      syncSend();
    },
    // { toolConfig: { visible, disabled }, ... }: only what is given changes.
    setControlState(state) {
      for (const [name, value] of Object.entries(state)) {
        const el = els[name];
        if (!el) continue;
        if (value.visible !== undefined) el.hidden = !value.visible;
        if (value.disabled !== undefined) el.disabled = Boolean(value.disabled);
      }
    },
    // The text of the Tool Config and Preset chips; it is also their tooltip.
    /** @param {{ toolConfig?: string, preset?: string }} [labels] */
    setLabels({ toolConfig, preset } = {}) {
      if (toolConfig !== undefined) { toolLabel.textContent = toolConfig; els.toolConfig.title = toolConfig; }
      if (preset !== undefined) {
        const text = preset || "Preset";
        presetLabel.textContent = text;
        els.preset.title = text;
      }
    },
    /** @param {{ visible?: boolean, rows?: any[], disabled?: boolean, onChange?: ((rows: any[], opts: { manual?: boolean, silent?: boolean }) => void) | null, resetExpanded?: boolean }} [opts] */
    setInstructions({ visible = false, rows, disabled: isOff = false, onChange = null, resetExpanded = false } = {}) {
      instVisible = Boolean(visible);
      instDisabled = Boolean(isOff);
      onInstChange = onChange;
      if (rows !== undefined) instRows = normalizeInstructionRows(rows);
      if (resetExpanded) expandedIndex = null;
      renderInstructions();
    },
    setInstructionsVisible(visible) {
      const next = Boolean(visible);
      if (instVisible === next) return;
      instVisible = next;
      renderInstructions();
    },
  };
}
