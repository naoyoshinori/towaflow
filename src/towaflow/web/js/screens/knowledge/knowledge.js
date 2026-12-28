import { api, attempt, isAbort } from "../../core/api.js";
import { watch } from "../../core/events.js";
import { h, icon, newButton, toast } from "../../ui/dom.js";
import { knowledgeMoreMenu, openKnowledgeModal, refreshKnowledgePresets, typeLabel } from "./knowledge-modal.js";
import { shell, setCrumb } from "../../shell/shell.js";
import { can } from "../../core/state.js";
import { createFilterBar } from "../../ui/filter-bar.js";

export const PAGE_SIZE = 20;

const KNOWLEDGE_TABS = [
  ["instruction", "Instruction"],
  ["task", "Task template"],
  ["preset", "Preset"],
];
const choices = {
  knowledge: { q: "", filters: {}, tab: "instruction" },
  notes: { q: "", filters: {} },
};

export function plainExcerpt(text) {
  return String(text || "")
    .replace(/```[^\n]*\n?/g, " ")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/[*_`~]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

export async function knowledgeView(mode = "knowledge") {
  await refreshKnowledgePresets();
  const isNotes = mode === "notes";
  const choice = isNotes ? choices.notes : choices.knowledge;
  const view = shell(isNotes ? "notes" : "knowledge");
  setCrumb([isNotes ? "Notes" : "Knowledge"]);
  let items = [];
  let more = false;
  let nextCursor = null;
  let loading = false;
  let draggingId = null;
  const container = h("div", { class: "ksections" });
  const moreBox = h("div", { class: "kmore" });
  const note = h("div", { class: "knote", "data-testid": "knowledge-empty-note" });

  const activeType = () => (isNotes ? "note" : choices.knowledge.tab || "instruction");

  const query = (cursor, size = PAGE_SIZE) => {
    const params = new URLSearchParams({ archive: "active", limit: String(size) });
    params.append("type", activeType());
    if (choice.q) params.set("q", choice.q);
    if (cursor) params.set("cursor", cursor);
    return `/knowledge?${params}`;
  };

  let again = null;
  async function load(append, keep = false) {
    if (loading) { if (!append) again = keep && again !== "reset" ? "keep" : "reset"; return; }
    loading = true;
    container.setAttribute("aria-busy", "true");
    try {
      const size = keep ? Math.min(200, Math.max(PAGE_SIZE, items.length)) : PAGE_SIZE;
      const res = await api("GET", query(append ? nextCursor : null, size));
      const page = res.items || [];
      items = append ? items.concat(page) : page;
      more = Boolean(res.page_info?.has_more);
      nextCursor = res.page_info?.next_cursor || null;
      draw();
    } catch (error) { if (!isAbort(error)) toast(error.message, true); } finally {
      loading = false;
      if (again) { const how = again; again = null; load(false, how === "keep"); }
      else container.removeAttribute("aria-busy");
    }
  }

  const refresh = () => load(false);
  const newType = () => activeType();
  const mayEdit = can("user", null);
  const menu = (item) => knowledgeMoreMenu(item, { onChanged: refresh });

  const togglePin = async (item, e) => {
    e.stopPropagation();
    if (!mayEdit) return;
    const updated = await attempt(() => api("PATCH", `/knowledge/${item.id}`, { pinned: !item.pinned_at }));
    if (updated) refresh();
  };

  const pinButton = (item) => {
    const isPinned = Boolean(item.pinned_at);
    return h("button", {
      type: "button",
      class: "iconbtn small pin-toggle kpin" + (isPinned ? " pin-on" : ""),
      title: isPinned ? "Unpin" : "Pin",
      "aria-label": isPinned ? "Unpin" : "Pin",
      "aria-pressed": String(isPinned),
      disabled: !mayEdit,
      onclick: (e) => togglePin(item, e),
    }, icon("pin"));
  };

  const reorderPinned = async (fromId, toId) => {
    if (!mayEdit || fromId === toId) return;
    const pinned = items.filter((it) => it.pinned_at);
    const ids = pinned.map((it) => it.id);
    const fromIdx = ids.indexOf(fromId);
    const toIdx = ids.indexOf(toId);
    if (fromIdx < 0 || toIdx < 0) return;
    ids.splice(fromIdx, 1);
    ids.splice(toIdx, 0, fromId);
    const byId = new Map(pinned.map((it) => [it.id, it]));
    const reorderedPinned = ids.map((id, idx) => ({ ...byId.get(id), pin_order: idx }));
    items = [...reorderedPinned, ...items.filter((it) => !it.pinned_at)];
    draw();
    const res = await attempt(() => api("PUT", "/knowledge/pin-order", { type: activeType(), ids }));
    if (!res) refresh();
  };

  const card = (item, draggable) => {
    const el = h("div", {
      class: "kcard" + (item.pinned_at ? " is-pinned" : ""),
      "data-testid": "knowledge-card",
      role: "listitem",
      tabindex: "0",
      "data-id": item.id,
      ...(draggable ? { draggable: "true" } : {}),
      onclick: () => openKnowledgeModal({ id: item.id, onChanged: refresh }),
      onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) openKnowledgeModal({ id: item.id, onChanged: refresh }); },
    },
      h("div", { class: "khead", "data-testid": "knowledge-card-head" }, h("h3", { class: "ktitle" }, item.title), pinButton(item)),
      h("p", { class: "kbody" }, plainExcerpt(item.excerpt)),
      mayEdit ? h("div", { class: "kfoot" }, menu(item)) : null);

    if (draggable) {
      el.addEventListener("dragstart", (e) => {
        draggingId = item.id;
        el.classList.add("dragging");
        e.dataTransfer?.setData("text/plain", String(item.id));
        if (e.dataTransfer) e.dataTransfer.effectAllowed = "move";
      });
      el.addEventListener("dragend", () => {
        draggingId = null;
        el.classList.remove("dragging");
        container.querySelectorAll(".kcard.drag-over").forEach((node) => node.classList.remove("drag-over"));
      });
      el.addEventListener("dragover", (e) => {
        if (draggingId === null || draggingId === item.id) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
        el.classList.add("drag-over");
      });
      el.addEventListener("dragleave", () => el.classList.remove("drag-over"));
      el.addEventListener("drop", (e) => {
        e.preventDefault();
        el.classList.remove("drag-over");
        const from = draggingId;
        draggingId = null;
        if (from !== null && from !== item.id) reorderPinned(from, item.id);
      });
    }
    return el;
  };

  function draw() {
    const pinned = items.filter((it) => it.pinned_at);
    const recent = items.filter((it) => !it.pinned_at);
    const sections = [];
    if (pinned.length) {
      sections.push(
        h("div", { class: "ksection-head" }, h("h2", { class: "ksection-title" }, "Pinned")),
        h("div", { class: "kgrid", role: "list" }, ...pinned.map((it) => card(it, mayEdit))),
      );
    }
    if (recent.length || !pinned.length) {
      if (pinned.length) sections.push(h("h2", { class: "ksection-title" }, "Recent"));
      sections.push(h("div", { class: "kgrid", role: "list" }, ...recent.map((it) => card(it, false))));
    }
    container.replaceChildren(...sections);
    const emptyNoun = isNotes ? "Notes" : `${typeLabel(activeType())}s`;
    // the note says something only when there is nothing to show
    note.hidden = items.length > 0;
    note.replaceChildren(...(items.length ? [] : [h("span", null, choice.q ? "No matches." : `No ${emptyNoun} yet.`)]));
    moreBox.replaceChildren(...(more ? [h("button", { type: "button", class: "btn", onclick: () => load(true) }, "Show more")] : []));
  }

  let tabBar = null;
  if (!isNotes) {
    tabBar = h("div", { class: "tabs", role: "tablist", "aria-label": "Knowledge types" });
    const renderTabs = () => {
      tabBar.replaceChildren(...KNOWLEDGE_TABS.map(([key, label]) => h("button", {
        type: "button",
        role: "tab",
        "aria-selected": String(key === choices.knowledge.tab),
        onclick: () => {
          if (key === choices.knowledge.tab) return;
          choices.knowledge.tab = key;
          renderTabs();
          nextCursor = null;
          load(false);
        },
      }, label)));
    };
    renderTabs();
  }

  const toolbar = createFilterBar({ state: choice, filters: [], placeholder: "Search title and content", onChange: refresh,
    actions: mayEdit ? [newButton(() => openKnowledgeModal({ type: newType(), onChanged: refresh }))] : [] }).el;

  view.replaceChildren(h("div", { class: "knowledge" }, toolbar, tabBar, note, container, moreBox));
  watch({ workspace: null, areas: ["knowledge"] }, () => load(false, true));
  await load(false);
}
