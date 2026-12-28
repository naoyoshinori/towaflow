import { api, attempt, isAbort } from "../../core/api.js";
import { navigate, subRoute } from "../../core/router.js";
import { can } from "../../core/state.js";
import { rightActions } from "../../shell/right-panel.js";
import { confirmDialog, h, iconButton, newButton, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { createListView } from "../../ui/list-view.js";
import { renderFormPage } from "../../ui/page-layout.js";
import { commandSection, definitionField, workflowsPath } from "./settings-definitions.js";

const workflowsListStates = {};

const WORKFLOW_PLACEHOLDERS = {
  display_name: "e.g. Run Tests",
  name: "e.g. run-tests",
  command: "e.g. pytest",
  options: "e.g. -q {{ work_directory }}",
};
const WORKFLOW_NAME_HINT = "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.";

/** @param {string} workspace @param {any} existing @param {{ onSaved?: (saved: any) => void }} [opts] */
export function workflowForm(workspace, existing, { onSaved = () => {} } = {}) {
  const base = workflowsPath(workspace);
  const cfg = existing?.config || {};
  const f = {
    name: h("input", { id: "nw-name", "data-testid": "workflow-name", type: "text", placeholder: WORKFLOW_PLACEHOLDERS.name, value: existing ? existing.name : "", disabled: !!existing }),
    display_name: h("input", { id: "nw-display-name", "data-testid": "workflow-display-name", type: "text", placeholder: WORKFLOW_PLACEHOLDERS.display_name, value: existing ? existing.display_name : "" }),
    command: h("input", { id: "nw-command", "data-testid": "workflow-command", type: "text", class: "mono", placeholder: WORKFLOW_PLACEHOLDERS.command, value: cfg.command || "" }),
    options: h("textarea", { id: "nw-options", "data-testid": "workflow-options", rows: 4, spellcheck: "false", placeholder: WORKFLOW_PLACEHOLDERS.options }, cfg.options || ""),
    timeout: h("input", { id: "nw-timeout", "data-testid": "workflow-timeout", type: "number", min: 1, step: 1, required: true, value: cfg.timeout_sec ?? 3600 }),
  };
  const guard = createFormGuard(() => JSON.stringify([f.name.value, f.display_name.value, f.command.value, f.options.value, f.timeout.value]));
  const reset = () => {
    const savedCfg = existing?.config || {};
    f.name.value = existing ? existing.name : "";
    f.display_name.value = existing ? existing.display_name : "";
    f.command.value = savedCfg.command || "";
    f.options.value = savedCfg.options || "";
    f.timeout.value = String(savedCfg.timeout_sec ?? 3600);
    section.refresh();
    clearFieldErrors(el);
    guard.sync();
  };
  const cancel = () => {
    if (!guard.isDirty()) return;
    confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
  };
  const saveButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn primary", type: "button", "data-testid": "workflow-submit", onclick: (event) => save(event) }, "Save"));
  const cancelButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn", type: "button", onclick: cancel }, "Cancel"));

  const save = (event) => guard.run(async () => {
    const rawTimeout = f.timeout.value.trim();
    const body = {
      name: existing ? existing.name : f.name.value.trim(),
      display_name: f.display_name.value.trim(),
      type: existing?.type || "command",
      config: {
        command: f.command.value.trim(),
        options: f.options.value,
        timeout_sec: rawTimeout === "" ? null : Number(rawTimeout),
      },
    };
    const result = await attemptForm(event.currentTarget, () => (
      existing ? api("PATCH", `${base}/${encodeURIComponent(existing.name)}`, body) : api("POST", base, body)
    ));
    const errTarget = el.querySelector(".fe")?.previousElementSibling;
    if (errTarget instanceof HTMLElement) errTarget.focus();
    if (result === undefined) return;
    toast("Workflow saved");
    existing = result;
    f.name.value = result.name;
    f.name.disabled = true;
    guard.markSaved();
    onSaved(result);
  });
  const section = commandSection({ command: "nw-command", options: "nw-options", commandField: "config.command", optionsField: "config.options" }, "Command", f.command, f.options, ["work_directory"], { path: base, kind: "workflow" },
    definitionField("Timeout (seconds)", "nw-timeout", f.timeout, "Positive number of seconds (default 3600).", "config.timeout_sec"),
    h("span", null, "Separate arguments with spaces or new lines. Quotes keep a value that contains spaces as one argument. Variables: ",
      h("code", { title: "The folder this Job uses. The Queue folder, or the Workspace folder when the Queue has none." }, "{{ work_directory }}")));
  const el = h("div", { class: "workflow-form", "data-testid": "workflow-form" },
    definitionField("Display name", "nw-display-name", f.display_name, null, "display_name"),
    definitionField("Name", "nw-name", f.name, WORKFLOW_NAME_HINT, "name"),
    ...section.fields,
    rightActions(saveButton, cancelButton),
    h("div", { class: "form-aside" }, section.resulting));
  bindFormActions(guard, el, { save: saveButton, cancel: cancelButton });
  return { el, isDirty: guard.isDirty };
}

export async function workflowsContent(host, workspace, itemId = null) {
  const body = host.body;
  const mayChange = can("user", workspace.name);
  const base = workflowsPath(workspace.name);
  const listHash = `#/w/${encodeURIComponent(workspace.name)}/settings/workflows`;

  if (itemId !== null) {
    if (!mayChange) { navigate(listHash); return; }
    const isNew = itemId === "new";
    const crumb = (flow) => host.setCrumb(["Workflows", flow ? flow.display_name || flow.name : "New Workflow"]);
    crumb(null);
    let current = null;
    if (!isNew) {
      try { current = await api("GET", `${base}/${encodeURIComponent(itemId)}`); } catch (error) {
        if (isAbort(error)) return;
        toast(error.message, true);
        navigate(listHash);
        return;
      }
      if (!host.alive("workflows")) return;
      crumb(current);
    }
    const form = workflowForm(workspace.name, current, {
      onSaved: (saved) => { crumb(saved); history.replaceState(null, "", `${listHash}/${encodeURIComponent(saved.name)}`); },
    });
    renderFormPage(body, listHash, form, current ? "Edit Workflow" : "New Workflow");
    return;
  }

  const open = (flow) => { navigate(subRoute(listHash, flow.name)); };
  const removeFlow = (flow) => confirmDialog("Delete this Workflow?", async () => {
    if ((await attempt(() => api("DELETE", `${base}/${encodeURIComponent(flow.name)}`))) !== undefined) {
      toast("Workflow deleted");
      await view.load();
    }
  }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
  const view = createListView({
    label: "Workflows", path: () => base, state: (workflowsListStates[workspace.name] ||= {}), defaultSort: "display_name", defaultOrder: "asc",
    searchPlaceholder: "Search workflows", empty: "No Workflows yet.", emptyFound: "No Workflow matches.",
    actions: mayChange ? [newButton(() => { navigate(subRoute(listHash, "new")); })] : [],
    rowKey: (v) => v.name, onPick: null,
    columns: [
      { key: "display_name", title: "Display name", width: "14rem", sort: "display_name", cell: (v) => h("b", null, v.display_name) },
      { key: "name", title: "Name", sort: "name", cls: "mono soft", cell: (v) => v.name },
      ...(mayChange ? [{
        key: "actions",
        title: "Actions",
        width: "4.5rem",
        icon: true,
        stop: true,
        cell: (v) => h("div", { class: "table-row-actions" },
          iconButton("edit", `Edit ${v.display_name || v.name}`, () => open(v), { class: "small" }),
          iconButton("trash", `Delete ${v.display_name || v.name}`, () => removeFlow(v), { class: "small danger" }),
        ),
      }] : []),
    ],
  });
  body.append(
    h("h1", { class: "sr-only" }, "Workflows"),
    h("p", { class: "meta" }, "Commands that run automatically after an Agent finishes a Job."),
    ...(mayChange ? [] : [h("p", { class: "meta" }, "This credential does not allow changing this.")]),
    view.el,
  );
  await view.load();
  if (!host.alive("workflows")) return;
  host.watch({ workspace: workspace.name, areas: ["workflows"] }, () => { view.load().catch(() => {}); });
}
