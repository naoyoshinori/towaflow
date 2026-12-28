import { api, attempt, isAbort, registerStopper } from "../../core/api.js";
import { agentsRoute, navigate, subRoute } from "../../core/router.js";
import { confirmDialog, h, icon, iconButton, newButton, toast } from "../../ui/dom.js";
import { watchNow } from "../../core/events.js";
import { createListView } from "../../ui/list-view.js";
import { presetForm } from "./preset-form.js";
import { invalidatePresetsCache } from "../../core/presets.js";
import { hideRight } from "../../shell/right-panel.js";
import { agentForm, loadAgents } from "../settings/settings-definitions.js";
import { renderFormPage as formPage, renderListPage } from "../../ui/page-layout.js";
import { setCrumb, shell } from "../../shell/shell.js";
import { can } from "../../core/state.js";

const PRESETS = agentsRoute("presets");
const TOOLS = agentsRoute("tools");
const toolListState = {};

// The Agents screens: #/agents/tools[/new|<name>] (the default) and #/agents/presets[/new|<id>]. Each list and each
// form is a screen of its own; the left panel's Agents menu reaches them.
export async function agentsView(section = "tools", id = null) {
  if (section === "presets") return id ? presetFormPage(id === "new" ? null : id) : presetsList();
  return id ? toolFormPage(id === "new" ? null : id) : toolsList();
}

async function presetFormPage(presetId) {
  if (!can("user", null)) { navigate(PRESETS); return; }
  const view = shell("agents");
  hideRight();
  const crumb = (preset) => setCrumb(["Agents", "Presets", preset ? preset.name : "New Preset"]);
  crumb(null);
  let current = null;
  if (presetId !== null) {
    try { current = await api("GET", `/agent-presets/${encodeURIComponent(presetId)}`); } catch (error) {
      if (isAbort(error)) return;
      toast(error.message, true);
      navigate(PRESETS);
      return;
    }
    crumb(current);
  }
  const agents = (await loadAgents().catch(() => [])) || [];
  const form = presetForm(current, {
    agents,
    onSaved: (saved) => { crumb(saved); history.replaceState(null, "", `${PRESETS}/${saved.id}`); },
  });
  formPage(view, PRESETS, form, current ? "Edit Preset" : "New Preset");
}

async function toolFormPage(toolName) {
  if (!can("admin", null)) { navigate(TOOLS); return; }
  const view = shell("agents");
  hideRight();
  const crumb = (tool) => setCrumb(["Agents", "Agent Tools", tool ? tool.display_name || tool.name : "New Agent Tool"]);
  crumb(null);
  let current = null;
  if (toolName !== null) {
    try { current = await api("GET", `/agent-tools/${encodeURIComponent(toolName)}`); } catch (error) {
      if (isAbort(error)) return;
      toast(error.message, true);
      navigate(TOOLS);
      return;
    }
    crumb(current);
  }
  const form = agentForm(current, {
    onSaved: (saved) => { crumb(saved); history.replaceState(null, "", `${TOOLS}/${encodeURIComponent(saved.name)}`); },
  });
  formPage(view, TOOLS, form, current ? "Edit Agent Tool" : "New Agent Tool");
}

function presetsList() {
  const view = shell("agents");
  setCrumb(["Agents", "Presets"]);
  hideRight();
  const mayEdit = can("user", null);
  const stops = [];
  registerStopper(() => stops.splice(0).forEach((stop) => stop()));
  const open = (item) => { navigate(subRoute(PRESETS, item.id)); };

  const remove = (item) => confirmDialog("Delete this preset?", async () => {
    if (await attempt(() => api("DELETE", `/agent-presets/${item.id}`)) !== undefined) {
      invalidatePresetsCache();
      toast("Preset deleted");
      await list.load();
    }
  }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });

  const reorder = async (fromKey, toKey, currentItems) => {
    if (!mayEdit) return;
    const ids = currentItems.map((it) => it.id);
    const fromIdx = ids.indexOf(Number(fromKey));
    const toIdx = ids.indexOf(Number(toKey));
    if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return;
    ids.splice(fromIdx, 1);
    ids.splice(toIdx, 0, Number(fromKey));
    invalidatePresetsCache();
    await attempt(() => api("PUT", "/agent-presets/order", { ids }));
    await list.load();
  };

  const list = createListView({
    label: "Presets",
    path: () => "/agent-presets",
    plain: true,
    empty: "No presets yet.",
    actions: mayEdit ? [newButton(() => { navigate(subRoute(PRESETS, "new")); })] : [],
    rowKey: (item) => item.id,
    onPick: null,
    onReorder: mayEdit ? reorder : null,
    columns: [
      {
        key: "name",
        title: "Name",
        width: "13rem",
        cell: (it) => h(
          "div",
          { class: "summary-name-cell" },
          mayEdit ? h("span", { class: "drag-handle", "aria-label": "Drag to reorder", title: "Drag to reorder" }, icon("grip")) : null,
          h("b", { class: "summary-name-text", title: it.name }, it.name),
        ),
      },
      {
        key: "settings",
        title: "Settings",
        cell: (it) => {
          const agent = it.agent_tool
            ? (it.agent_tool.status === "missing"
              ? `Missing (${it.agent_tool.name})`
              : (it.agent_config_name
                ? `${it.agent_tool.display_name || it.agent_tool.name} ${it.agent_config_name}`
                : (it.agent_tool.display_name || it.agent_tool.name)))
            : "—";
          const instructions = it.prompt_knowledges || [];
          const line = (labelText, value, { soft = false } = {}) => h(
            "div",
            { class: "summary-line" },
            h("span", { class: "summary-label" }, `${labelText}:`),
            h("span", { class: ["summary-value", soft ? "soft" : ""].filter(Boolean).join(" "), title: value }, value),
          );
          const instructionsBlock = instructions.length
            ? h(
              "div",
              { class: "summary-group" },
              h("div", { class: "summary-line" }, h("span", { class: "summary-label" }, "Instructions:")),
              h(
                "ul",
                { class: "summary-bullets" },
                ...instructions.map((k) => h(
                  "li",
                  { class: "summary-bullet" },
                  h("span", { class: "summary-bullet-mark", "aria-hidden": "true" }, "-"),
                  h("span", { class: "summary-value", title: k.title }, k.title),
                )),
              ),
            )
            : line("Instructions", "—", { soft: true });
          return h(
            "div",
            { class: "summary-lines" },
            line("Agent", agent, { soft: !it.agent_tool }),
            instructionsBlock,
          );
        },
      },
      ...(mayEdit ? [{
        key: "actions",
        title: "Actions",
        width: "4.5rem",
        icon: true,
        stop: true,
        cell: (it) => h("div", { class: "table-row-actions" },
          iconButton("edit", `Edit ${it.name}`, () => open(it), { class: "small" }),
          iconButton("trash", `Delete ${it.name}`, () => remove(it), { class: "small danger" }),
        ),
      }] : []),
    ],
  });
  list.el.classList.add("summary-list");

  renderListPage(view, {
    title: "Presets",
    intro: "Combine an Agent and an Instruction into a reusable preset.",
    content: list.el,
    className: "agents-list-wrap",
    testId: "agents-list",
    tag: "div",
  });
  stops.push(watchNow({ workspace: null, areas: ["definitions"] }, () => { list.load().catch(() => {}); }));
  return Promise.resolve();
}

function toolsList() {
  const view = shell("agents");
  setCrumb(["Agents", "Agent Tools"]);
  hideRight();
  const mayEdit = can("admin", null);
  const stops = [];
  registerStopper(() => stops.splice(0).forEach((stop) => stop()));
  const open = (a) => { navigate(subRoute(TOOLS, a.name)); };
  const remove = (agent) => confirmDialog("Delete this Agent Tool?", async () => {
    if (await attempt(() => api("DELETE", `/agent-tools/${encodeURIComponent(agent.name)}`)) === undefined) return false;
    toast("Agent Tool deleted");
    await list.load();
  }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
  const list = createListView({
    label: "Agent Tools",
    path: () => "/agent-tools",
    state: toolListState,
    defaultSort: "display_name",
    defaultOrder: "asc",
    searchPlaceholder: "Search agent tools",
    empty: "No Agent Tools yet.",
    emptyFound: "No Agent Tool matches.",
    filters: [{ key: "type", kind: "multi", label: "Type", param: "type", options: [["acp", "ACP"], ["command", "Command"]] }],
    actions: mayEdit ? [newButton(() => { navigate(subRoute(TOOLS, "new")); })] : [],
    rowKey: (a) => a.name,
    onPick: null,
    columns: [
      { key: "display_name", title: "Display name", sort: "display_name", cell: (a) => h("b", null, a.display_name) },
      { key: "name", title: "Name", width: "11rem", sort: "name", cls: "mono soft", cell: (a) => a.name },
      { key: "type", title: "Type", width: "7rem", sort: "type", narrow: false, cell: (a) => (a.type === "acp" ? "ACP" : "Command") },
      ...(mayEdit ? [{
        key: "actions",
        title: "Actions",
        width: "4.5rem",
        icon: true,
        stop: true,
        cell: (a) => h("div", { class: "table-row-actions" },
          iconButton("edit", `Edit ${a.display_name || a.name}`, () => open(a), { class: "small" }),
          iconButton("trash", `Delete ${a.display_name || a.name}`, () => remove(a), { class: "small danger" }),
        ),
      }] : []),
    ],
  });
  renderListPage(view, {
    title: "Agent Tools",
    intro: "Configure the Agents available in TowaFlow.",
    content: list.el,
    className: "agents-list-wrap",
    testId: "agents-list",
    tag: "div",
  });
  stops.push(watchNow({ workspace: null, areas: ["definitions"] }, () => { list.load().catch(() => {}); }));
  return Promise.resolve();
}
