import { api, registerStopper } from "../../core/api.js";
import { listAgentTools, listWorkflows } from "../../core/api-client.js";
import { confirmDialog, h, icon, iconButton, openDialog, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { rightActions } from "../../shell/right-panel.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { when } from "../../core/format.js";
import { currentWorkspace } from "../../core/state.js";

// One form adds an agent or edits a registered one (the name of an existing agent is fixed). Type "acp" names an Agent
// Client Protocol CLI and its arguments; type "command" runs a command line.
// An Agent speaks the Agent Client Protocol, or runs a command line. The menu lists ACP first.
export const AGENT_TYPES = ["acp", "command"];

// The Agents a Chat, a Job or a Task can use (not the other kinds the server may list), and with the Workflows, the
// definitions a screen offers. Both read the server each time: a definition changed in Settings is seen at once. They
// throw when the credential may not read definitions; each screen says what it shows then.
/** @returns {Promise<import("../../core/api-client.js").AgentToolSummaryResponse[]>} */
export const loadAgents = async () => (await listAgentTools()).filter((a) => AGENT_TYPES.includes(a.type));
export const workflowsPath = (workspace) => `/workspaces/${encodeURIComponent(workspace)}/workflows`;
export const loadDefinitions = async () => {
  const [agents, workflows] = await Promise.all([loadAgents(), listWorkflows(currentWorkspace)]);
  return { agents, workflows };
};

export const AGENT_TYPE_LABELS = {
  acp: "Agent Client Protocol (ACP)",
  command: "Command",
};

const typeSelect = (id, value, types, labels = {}, defaultValue = "command", testId = null) =>
  h("select", { id, ...(testId ? { "data-testid": testId } : {}) }, types.map((t) =>
    h("option", { value: t, selected: t === (value || defaultValue) }, labels[t] || (t === "command" ? "Command" : t))));

// Variables an option can use, and what each is replaced with in the preview below the options.
const VARIABLES = {
  work_directory: ["The folder this run uses. A Job uses the Queue folder; a Chat uses the Workspace folder.", "/path/to/work"],
  session_id: ["The ID of this Chat or Job, so the Agent can continue the same session.", "0f8e1c52-3b7a-4d1e-9a6b-2c4d5e6f7a8b"],
  prompt: ["The Task text, or the Chat message just sent.", "Example prompt"],
};

const quoted = (arg) => (/^[\w@%+=:,./-]+$/.test(arg) ? arg : JSON.stringify(arg));

// The command as the server would start it, with example values. The server splits and checks the options (the one
// place that does), so a problem is exactly what saving or running would report.
export async function previewCommand(path, kind, command, options) {
  if (!command) return { text: "(no command set)", ok: true };
  const r = await api("POST", `${path}/preview`, { command, options, kind });
  return r.ok ? { text: r.arguments.map(quoted).join(" "), ok: true } : { text: r.message, ok: false };
}

// `name` is the request field the server reports a problem under (`data-field`): the problem is shown under the input.
export const definitionField = (caption, id, control, hint = null, name = null) =>
  h("div", { class: "field", ...(name ? { "data-field": name } : {}) }, h("label", { for: id }, caption), control, hint ? h("span", { class: "ds" }, hint) : null);
const field = definitionField;

// Command and Options with the variables they may use and the resulting command line (example values).
export function commandSection(ids, caption, command, options, allowed, preview_for, after = null, hint = null) {
  const preview = h("pre", { class: "cmdpreview", "data-testid": "command-preview", "aria-live": "polite" });
  let latest = 0, timer = null;
  const listening = new AbortController();  // the inputs outlive the section (the Agent form builds a new one per tab): `dispose` lets go
  const refresh = () => {
    const mine = ++latest;
    clearTimeout(timer);
    timer = setTimeout(async () => {
      let r;
      try { r = await previewCommand(preview_for.path, preview_for.kind, command.value.trim(), options.value); }
      catch (error) { r = { text: error.message, ok: false }; }
      if (mine !== latest) return;  // a newer edit has its own answer coming
      preview.textContent = r.text; preview.classList.toggle("bad", !r.ok);
    }, 150);
  };
  command.addEventListener("input", refresh, { signal: listening.signal });
  options.addEventListener("input", refresh, { signal: listening.signal });
  refresh();
  const fields = [
    field(caption, ids.command, command, null, ids.commandField),
    field("Options", ids.options, options,
      hint || (allowed.length ? h("span", null, "Variables: ", allowed.map((name) => h("code", { title: VARIABLES[name][0] }, `{{ ${name} }}`))) : null), ids.optionsField),
    ...(after ? [after] : []),
  ];
  let unregisterStopper = null;
  const dispose = () => {
    unregisterStopper?.();
    unregisterStopper = null;
    listening.abort();
    clearTimeout(timer);
    latest++;
  };
  unregisterStopper = registerStopper(dispose);
  return {
    fields,
    // The resulting command is shown under the pane's buttons, so it travels with the section as a property.
    resulting: h("div", { class: "field" }, h("span", { class: "nm" }, "Resulting command (example values)"), preview),
    refresh,
    dispose,  // no more listeners, no pending or late preview
  };
}

// What a type does, shown under the Type menu.
const AGENT_INTROS = {
  command: "Runs a one-shot command per turn for auxiliary checks or testing.",
  acp: "Connects to an interactive Agent CLI over ACP.",
};
const AGENT_PLACEHOLDERS = {
  display_name: "e.g. Antigravity CLI",
  name: "e.g. antigravity-cli",
  command: "e.g. agy",
  options: "e.g. acp",
};
const COMMAND_VARIABLES = ["work_directory", "session_id", "prompt"];

// One line of what a config sets, for the list.
const settingsSummary = (settings) => {
  const keys = Object.keys(settings || {});
  return keys.length ? keys.map((key) => `${key}: ${JSON.stringify(settings[key])}`).join(", ") : "No settings";
};

// A small dialog that adds or edits one config (a name and its session settings as JSON). `taken` are the other names.
// `onSave(config)` runs when the input is valid; the form saves all configs with the Agent.
const CONFIG_JSON_PLACEHOLDER = JSON.stringify({ model: "model-name", thought_level: "high", mode: "auto" }, null, 2);

function configDialog(config, taken, onSave) {
  const title = config ? "Edit config" : "Add config";
  const name = h("input", { id: "na-config-name", class: "title-input", "data-testid": "config-name", type: "text", placeholder: "Name", "aria-label": "Name", value: config?.name || "" });
  const settings = h("textarea", { id: "na-config-settings", class: "mono config-json-input", "data-testid": "config-settings", "aria-label": "Settings (JSON)", rows: 10, spellcheck: "false", placeholder: CONFIG_JSON_PLACEHOLDER },
    config && Object.keys(config.session_settings).length ? JSON.stringify(config.session_settings, null, 2) : "");
  const header = h("header", { class: "panel-header" }, name);
  const nameError = h("div", { class: "config-error-slot" });
  const settingsError = h("div", { class: "config-error-slot" });
  const clearProblem = (host, control) => {
    control.removeAttribute("aria-invalid");
    host.replaceChildren();
  };
  const problem = (host, control, message) => {
    control.setAttribute("aria-invalid", "true");
    host.replaceChildren(h("p", { class: "fe", "data-testid": "field-error", role: "alert" }, message));
    control.addEventListener("input", () => clearProblem(host, control), { once: true });
  };
  const modal = openDialog({
    className: "panel dialog config-dialog editor-surface",
    ariaLabel: title,
  });
  const submit = () => {
    clearProblem(nameError, name);
    clearProblem(settingsError, settings);
    const label = name.value.trim();
    let parsed = {};
    let bad = false;
    if (!label) { problem(nameError, name, "Name is required."); bad = true; }
    else if (taken.includes(label)) { problem(nameError, name, `A config named "${label}" already exists.`); bad = true; }
    const text = settings.value.trim();
    if (text) {
      try { parsed = JSON.parse(text); } catch (error) { problem(settingsError, settings, `Not valid JSON: ${error.message}`); bad = true; }
      if (!bad && (parsed === null || typeof parsed !== "object" || Array.isArray(parsed))) { problem(settingsError, settings, "Settings must be a JSON object."); bad = true; }
      if (!bad) {
        const wrong = Object.entries(parsed).find(([, value]) => !["string", "boolean", "number"].includes(typeof value));
        if (wrong) { problem(settingsError, settings, `"${wrong[0]}" must be a string, boolean or number.`); bad = true; }
      }
    }
    if (bad) return;
    onSave({ name: label, session_settings: parsed });
    modal.close();
  };
  modal.dialog.append(
    header,
    h("div", { class: "panel-body" }, nameError, settings, settingsError),
    h("footer", { class: "panel-footer" },
      h("div", { class: "panel-footer-right" },
        h("button", { type: "button", class: "btn flat", onclick: modal.close }, "Cancel"),
        h("button", { type: "button", class: "btn primary", "data-testid": "config-save", onclick: submit }, "Save"))),
  );
  modal.mount();
  name.focus();
}

// The Agent Tool form, drawn in the center panel (Create and Edit). `existing` is the registered tool or null. `onSaved(saved)` runs after
// a save (the page switches to Edit in place after a create) and `onDeleted()` after a confirmed delete. Returns the form
// element and `isDirty()`, which is true while the fields differ from what was last saved.
const AGENT_NAME_HINT = "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.";

/** @param {any} existing @param {{ onSaved?: (saved: any) => void }} [opts] */
export function agentForm(existing, { onSaved = () => {} } = {}) {
  const cfg = existing?.config || {};
  const f = {
    name: h("input", { id: "na-name", "data-testid": "agent-name", type: "text", placeholder: AGENT_PLACEHOLDERS.name, value: existing ? existing.name : "", disabled: !!existing }),
    display_name: h("input", { id: "na-display-name", "data-testid": "agent-display-name", type: "text", placeholder: AGENT_PLACEHOLDERS.display_name, value: existing ? existing.display_name : "" }),
    type: typeSelect("na-type", existing ? existing.type : "acp", AGENT_TYPES, AGENT_TYPE_LABELS, "acp", "agent-type"),
    command: h("input", { id: "na-command", "data-testid": "agent-command", type: "text", class: "mono", placeholder: AGENT_PLACEHOLDERS.command, value: cfg.command || "" }),
    options: h("textarea", { id: "na-options", "data-testid": "agent-options", rows: 4, spellcheck: "false", placeholder: AGENT_PLACEHOLDERS.options }, cfg.options || ""),
  };
  const initialConfigs = (src) => {
    const list = (src?.config?.configs || []).map((item) => ({ name: item.name, session_settings: { ...item.session_settings } }));
    return list.length ? list : [{ name: "Default", session_settings: {} }];
  };
  const cloneProbe = (probe) => (probe ? structuredClone(probe) : null);
  let configs = initialConfigs(existing);
  let probeState = cloneProbe(cfg.probe_result || null);  // { ok, result, message, tested_at } of the last Test connection

  // Connection: start the CLI as typed (not saved) and show pass/fail summary + collapsible JSON.
  const probeStatus = h("span", { class: "st", "data-testid": "agent-probe-status" });
  const probeTime = h("span", { class: "meta" });
  const probeSummaryLine = h("div", { class: "probe-summary-row", "data-testid": "agent-probe-tested", hidden: true }, probeStatus, probeTime);
  const probeResult = h("pre", { class: "cmdpreview", "data-testid": "agent-probe-result", "aria-live": "polite" });
  const probeDetails = h("details", { class: "fold probe-fold", "data-testid": "agent-probe-details", hidden: true },
    h("summary", null, h("span", null, "Response JSON"), h("span", { class: "fold-arrow", "aria-hidden": "true" }, icon("chevron"))),
    probeResult);
  const probeButton = h("button", { class: "btn", "data-testid": "agent-probe-button", type: "button" }, "Test connection");
  const paintProbe = () => {
    probeSummaryLine.hidden = probeDetails.hidden = !probeState;
    if (!probeState) return;
    probeStatus.className = "st " + (probeState.ok ? "ok" : "bad");
    probeStatus.replaceChildren(h("i"), probeState.ok ? "Connected" : "Failed");
    probeTime.textContent = probeState.tested_at ? `Last tested: ${when(probeState.tested_at)}` : "";
    probeResult.classList.toggle("bad", !probeState.ok);
    probeResult.textContent = probeState.ok ? JSON.stringify(probeState.result, null, 2) : probeState.message;
  };
  const testConnection = async () => {
    probeButton.disabled = true;
    probeSummaryLine.hidden = false;
    probeStatus.className = "st";
    probeStatus.replaceChildren("Connecting…");
    probeTime.textContent = "";
    probeDetails.hidden = true;
    try {
      const r = await api("POST", "/agent-tools/probe", { command: f.command.value.trim(), options: f.options.value });
      probeState = { ok: Boolean(r.ok), result: r.ok ? r.result : null, message: r.ok ? null : r.message, tested_at: new Date().toISOString() };
    } catch (error) { probeState = { ok: false, result: null, message: error.message, tested_at: new Date().toISOString() }; }
    finally { syncProbe(); }
    paintProbe();
    guard.sync();
  };
  probeButton.addEventListener("click", testConnection);
  const syncProbe = () => { probeButton.disabled = f.type.value !== "acp" || !f.command.value.trim(); };
  f.command.addEventListener("input", syncProbe); syncProbe();
  paintProbe();

  // Config: existing data-table with drag-and-drop row reordering (matching Presets).
  const addConfigButton = iconButton("plus", "Add config", () => configDialog(null, configs.map((c) => c.name), (next) => { configs.push(next); paintConfigs(); guard.sync(); }), { class: "small" });
  addConfigButton.setAttribute("data-testid", "config-add");
  const configBody = h("tbody");
  const configTable = h("div", { class: "data-table-wrap", "data-testid": "agent-config-list" },
    h("table", { class: "data-table static", "aria-label": "Configs" },
      h("colgroup", null,
        h("col", { style: "width: 2rem" }),
        h("col", { style: "width: 10rem" }),
        h("col"),
        h("col", { style: "width: 4.5rem" })),
      h("thead", null, h("tr", null,
        h("th", { class: "icon-col", scope: "col" }, h("span", { class: "sr-only" }, "Reorder")),
        h("th", { scope: "col" }, "Name"),
        h("th", { scope: "col" }, "Settings"),
        h("th", { class: "icon-col actions-col", scope: "col" }, h("span", { class: "sr-only" }, "Actions"), addConfigButton))),
      configBody));
  let draggingIndex = null;
  const paintConfigs = () => {
    const acp = f.type.value === "acp";
    configBody.replaceChildren(...configs.map((item, index) => {
      let fromHandle = false;
      const tr = h("tr", { "data-testid": "agent-config-row", "data-key": String(index) },
        h("td", { class: "icon-col" }, h("span", { class: "drag-handle", "aria-label": "Drag to reorder", title: "Drag to reorder" }, icon("grip"))),
        h("td", null, h("b", { class: "config-name" }, item.name)),
        h("td", { class: "mono soft" }, settingsSummary(item.session_settings)),
        h("td", { class: "icon-col actions-col" }, h("div", { class: "table-row-actions" },
          (() => { const b = iconButton("edit", `Edit ${item.name}`, () => configDialog(item, configs.filter((_, i) => i !== index).map((c) => c.name), (next) => { configs[index] = next; paintConfigs(); guard.sync(); }), { class: "small", disabled: !acp }); b.setAttribute("data-testid", "config-edit"); return b; })(),
          (() => { const b = iconButton("trash", `Delete ${item.name}`, () => { if (configs.length <= 1) return; confirmDialog("Delete this config?", () => { configs.splice(index, 1); paintConfigs(); guard.sync(); }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" }); }, { class: "small danger", disabled: !acp || configs.length <= 1 }); b.setAttribute("data-testid", "config-delete"); return b; })())));
      tr.addEventListener("pointerdown", (e) => {
        if (f.type.value !== "acp") { fromHandle = false; tr.draggable = false; return; }
        fromHandle = Boolean(e.target instanceof Element && e.target.closest(".drag-handle"));
        tr.draggable = fromHandle;
      });
      tr.addEventListener("pointerup", () => { fromHandle = false; tr.draggable = false; });
      tr.addEventListener("dragstart", (e) => {
        if (!fromHandle) { e.preventDefault(); return; }
        draggingIndex = index;
        tr.classList.add("dragging");
        e.dataTransfer?.setData("text/plain", String(index));
      });
      tr.addEventListener("dragend", () => {
        fromHandle = false; tr.draggable = false; draggingIndex = null;
        tr.classList.remove("dragging");
        configBody.querySelectorAll("tr.drag-over").forEach((n) => n.classList.remove("drag-over"));
      });
      tr.addEventListener("dragover", (e) => {
        if (draggingIndex === null || draggingIndex === index) return;
        e.preventDefault();
        configBody.querySelectorAll("tr.drag-over").forEach((n) => n.classList.remove("drag-over"));
        tr.classList.add("drag-over");
      });
      tr.addEventListener("drop", (e) => {
        if (draggingIndex === null || draggingIndex === index) return;
        e.preventDefault();
        const [moved] = configs.splice(draggingIndex, 1);
        configs.splice(index, 0, moved);
        draggingIndex = null;
        paintConfigs();
        guard.sync();
      });
      return tr;
    }));
  };
  paintConfigs();

  const guard = createFormGuard(() => JSON.stringify([f.name.value, f.display_name.value, f.type.value, f.command.value, f.options.value, configs, probeState]));
  const reset = () => {
    const savedCfg = existing?.config || {};
    f.name.value = existing ? existing.name : "";
    f.display_name.value = existing ? existing.display_name : "";
    f.type.value = existing ? existing.type : "acp";
    f.command.value = savedCfg.command || "";
    f.options.value = savedCfg.options || "";
    configs = initialConfigs(existing);
    probeState = cloneProbe(savedCfg.probe_result || null);
    syncType();
    paintProbe();
    clearFieldErrors(el);
    guard.sync();
  };
  const cancel = () => {
    if (!guard.isDirty()) return;
    confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
  };
  const cancelButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn", type: "button", "data-testid": "agent-cancel", onclick: cancel }, "Cancel"));
  const saveButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn primary", type: "button", "data-testid": "agent-submit", onclick: (event) => save(event) }, "Save"));
  const save = (event) => guard.run(async () => {
    const acp = f.type.value === "acp";
    const body = {
      name: existing ? existing.name : f.name.value.trim(),
      display_name: f.display_name.value.trim(),
      type: f.type.value,
      config: acp
        ? {
          command: f.command.value.trim(),
          options: f.options.value,
          configs,
          probe_result: probeState,
        }
        : { command: f.command.value.trim(), options: f.options.value },
    };
    const result = await attemptForm(event.currentTarget, () => existing ? api("PATCH", `/agent-tools/${encodeURIComponent(existing.name)}`, body) : api("POST", "/agent-tools", body));
    const errTarget = el.querySelector(".fe")?.previousElementSibling;
    if (errTarget instanceof HTMLElement) errTarget.focus();
    if (result === undefined) return;
    toast("Agent Tool saved");
    existing = result;
    f.name.value = result.name;
    f.name.disabled = true;
    guard.markSaved();
    onSaved(result);
  });

  // Unified single-page form: stable layout without hiding sections or rebuilding inputs on Type change.
  const typeHint = h("span", { "data-testid": "agent-type-intro" });
  const previewFor = { path: "/agent-tools", kind: f.type.value === "acp" ? "acp" : "command" };
  const section = commandSection(
    { command: "na-command", options: "na-options", commandField: "config.command", optionsField: "config.options" },
    "Command", f.command, f.options, COMMAND_VARIABLES, previewFor,
  );
  const connectionSection = h("div", { class: "field", "data-field": "probe_result", "data-testid": "agent-connection-section" },
    h("span", { class: "nm" }, "Connection"),
    h("div", { class: "form-actions probe-action-row" }, probeButton, probeSummaryLine),
    probeDetails);
  const configSection = h("div", { class: "field", "data-field": "configs", "data-testid": "agent-config-section" },
    h("span", { class: "nm" }, "Session configs"),
    configTable);
  const syncType = () => {
    const acp = f.type.value === "acp";
    const kind = acp ? "acp" : "command";
    typeHint.textContent = AGENT_INTROS[kind];
    previewFor.kind = kind;
    section.refresh();
    addConfigButton.disabled = !acp;
    connectionSection.classList.toggle("agent-section-disabled", !acp);
    configSection.classList.toggle("agent-section-disabled", !acp);
    syncProbe();
    paintConfigs();
  };
  f.type.addEventListener("change", syncType);
  syncType();
  const el = h("div", { class: "agent-tool-form", "data-testid": "agent-tool-form" },
    field("Display name", "na-display-name", f.display_name, null, "display_name"),
    field("Name", "na-name", f.name, AGENT_NAME_HINT, "name"),
    field("Type", "na-type", f.type, typeHint, "type"),
    ...section.fields,
    configSection,
    connectionSection,
    rightActions(saveButton, cancelButton),
    h("div", { class: "form-aside" }, section.resulting));
  bindFormActions(guard, el, { save: saveButton, cancel: cancelButton });
  return { el, isDirty: guard.isDirty };
}
