import { api, apiItems, attempt, isAbort } from "../../core/api.js";
import { navigate, subRoute } from "../../core/router.js";
import { can, loadWorkspaces } from "../../core/state.js";
import { rightActions } from "../../shell/right-panel.js";
import { closePopup, confirmDialog, h, icon, iconButton, newButton, openChipMenu, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { createListView } from "../../ui/list-view.js";
import { renderFormPage } from "../../ui/page-layout.js";
import { workflowsPath } from "./settings-definitions.js";

const QUEUE_PLACEHOLDERS = {
  name: "e.g. Main Queue",
  work_directory: "e.g. /workspace/my-project",
};
const QUEUE_DIR_HINT = "Absolute path, or path relative to the Workspace work directory. Leave empty to use the Workspace work directory.";

function menuSelectControl({ id, label, emptyLabel, emptyMenuText, list, initialValue, disabled, onChange }) {
  let value = initialValue;
  const labelNode = h("span", { class: "form-select-label" });
  const paint = () => {
    if (!value) {
      labelNode.textContent = emptyLabel;
      labelNode.classList.add("is-empty");
      return;
    }
    const found = list.find(([v]) => v === value);
    labelNode.textContent = found ? found[1] : value;
    labelNode.classList.remove("is-empty");
  };
  const menuItems = () => {
    const items = list.length
      ? list.map(([v, text]) => ({
        text,
        current: v === value,
        onclick: () => { value = v; paint(); onChange(value); },
      }))
      : [{ text: emptyMenuText, disabled: true }];
    if (list.length || value) {
      items.push({
        text: emptyLabel,
        dividerBefore: true,
        current: !value,
        onclick: () => { value = ""; paint(); onChange(value); },
      });
    }
    return items;
  };
  const button = h("button", {
    id,
    type: "button",
    class: "form-select-btn",
    "aria-haspopup": "menu",
    "aria-expanded": "false",
    disabled,
    onclick: () => {
      if (button.getAttribute("aria-expanded") === "true") closePopup();
      else openChipMenu(button, menuItems(), { label });
    },
  }, labelNode, icon("chevron"));
  paint();
  return {
    el: button,
    getValue: () => value,
    setValue: (next) => {
      value = next;
      paint();
    },
  };
}

export async function queuesContent(host, workspace, itemId = null) {
  const body = host.body;
  const mayChange = can("user", workspace.name);
  const base = `/workspaces/${encodeURIComponent(workspace.name)}/queues`;
  const listHash = `#/w/${encodeURIComponent(workspace.name)}/settings/queues`;

  if (itemId !== null) {
    const isNew = itemId === "new";
    if (isNew && !mayChange) { navigate(listHash); return; }
    const crumb = (q) => host.setCrumb(["Queues", q ? q.name : "New Queue"]);
    crumb(null);
    let current = null;
    let presetList = [];
    let workflowList = [];
    try {
      const [loadedCurrent, loadedPresets, loadedWorkflows] = await Promise.all([
        isNew ? Promise.resolve(null) : api("GET", `${base}/${encodeURIComponent(itemId)}`),
        api("GET", "/agent-presets").then((r) => r.items || []),
        apiItems(workflowsPath(workspace.name)),
      ]);
      current = loadedCurrent;
      presetList = loadedPresets;
      workflowList = loadedWorkflows;
    } catch (error) {
      if (isAbort(error)) return;
      toast(error.message, true);
      navigate(listHash);
      return;
    }
    if (!host.alive("queues")) return;
    if (current) crumb(current);
    const queueField = (caption, id, control, name, hint = null) =>
      h("div", { class: "field", "data-field": name }, h("label", { for: id }, caption), control, hint ? h("span", { class: "ds" }, hint) : null);
    const name = h("input", {
      id: "pq-name",
      type: "text",
      placeholder: QUEUE_PLACEHOLDERS.name,
      value: current ? current.name : "",
      disabled: !mayChange,
    });
    const dir = h("input", {
      id: "pq-dir",
      type: "text",
      class: "mono",
      placeholder: QUEUE_PLACEHOLDERS.work_directory,
      value: current ? current.work_directory || "" : "",
      disabled: !mayChange,
    });
    const curPreset = current?.preset || null;
    const curWorkflow = current?.workflow || null;
    const presetSel = menuSelectControl({
      id: "pq-preset",
      label: "Preset",
      emptyLabel: "No Preset",
      emptyMenuText: "No Presets yet",
      list: presetList.map((item) => [String(item.id), item.name]),
      initialValue: curPreset?.id != null ? String(curPreset.id) : "",
      disabled: !mayChange,
      onChange: () => guard.sync(),
    });
    const workflowSel = menuSelectControl({
      id: "pq-workflow",
      label: "Workflow",
      emptyLabel: "No Workflow",
      emptyMenuText: "No Workflows yet",
      list: workflowList.map((item) => [item.name, item.display_name || item.name]),
      initialValue: curWorkflow?.name || "",
      disabled: !mayChange,
      onChange: () => guard.sync(),
    });
    const guard = createFormGuard(() => JSON.stringify([name.value, dir.value, presetSel.getValue(), workflowSel.getValue()]));
    const isDirty = () => mayChange && guard.isDirty();
    const reset = () => {
      const savedPreset = current?.preset || null;
      const savedWorkflow = current?.workflow || null;
      name.value = current ? current.name : "";
      dir.value = current ? current.work_directory || "" : "";
      presetSel.setValue(savedPreset?.id != null ? String(savedPreset.id) : "");
      workflowSel.setValue(savedWorkflow?.name || "");
      clearFieldErrors(el);
      guard.sync();
    };
    const cancel = () => {
      if (!isDirty()) return;
      confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
    };
    const save = (event) => guard.run(async () => {
      const creating = !current;
      const payload = {
        name: name.value.trim(),
        work_directory: dir.value.trim() || null,
        preset_id: presetSel.getValue() ? Number(presetSel.getValue()) : null,
        workflow_name: workflowSel.getValue() || null,
      };
      const saved = await attemptForm(event.currentTarget, () => (
        current ? api("PATCH", `${base}/${encodeURIComponent(current.number)}`, payload) : api("POST", base, payload)
      ));
      if (saved === undefined) return;
      await loadWorkspaces().catch(() => {});
      toast("Queue saved");
      current = saved;
      name.value = saved.name;
      dir.value = saved.work_directory || "";
      presetSel.setValue(saved.preset?.id != null ? String(saved.preset.id) : "");
      workflowSel.setValue(saved.workflow?.name || "");
      guard.markSaved();
      crumb(saved);
      if (creating) history.replaceState(null, "", `${listHash}/${encodeURIComponent(saved.number)}`);
    });
    const saveButton = mayChange ? /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "btn primary", onclick: save }, "Save")) : null;
    const cancelButton = mayChange ? /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "btn", onclick: cancel }, "Cancel")) : null;
    const el = h("div", { class: "queue-form", "data-testid": "queue-form" },
      queueField("Name", "pq-name", name, "name"),
      queueField("Preset", "pq-preset", presetSel.el, "preset_id"),
      queueField("Workflow", "pq-workflow", workflowSel.el, "workflow_name"),
      queueField("Work directory", "pq-dir", dir, "work_directory", QUEUE_DIR_HINT),
      mayChange
        ? rightActions(saveButton, cancelButton)
        : h("p", { class: "meta" }, "This credential does not allow changing this."));
    if (mayChange) bindFormActions(guard, el, { save: saveButton, cancel: cancelButton });
    renderFormPage(body, listHash, { el, isDirty }, current ? "Edit Queue" : "New Queue");
    return;
  }

  const open = (q) => { navigate(subRoute(listHash, q.number)); };
  const remove = (q) => confirmDialog("Delete this Queue?", async () => {
    if ((await attempt(() => api("DELETE", `${base}/${encodeURIComponent(q.number)}`))) !== undefined) {
      await loadWorkspaces().catch(() => {});
      toast("Queue deleted");
      await view.load();
    }
  }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
  const reorder = async (fromKey, toKey, items) => {
    const numbers = items.map((q) => q.number).filter((num) => String(num) !== fromKey);
    const toIdx = numbers.findIndex((num) => String(num) === toKey);
    if (toIdx < 0) return;
    numbers.splice(toIdx, 0, Number(fromKey));
    await attempt(() => api("PUT", `${base}/order`, { numbers }));
    await loadWorkspaces().catch(() => {});
    await view.load();
  };
  const view = createListView({
    label: "Queues", path: () => base, plain: true, state: {},
    empty: "No Queues yet.", actions: mayChange ? [newButton(() => { navigate(subRoute(listHash, "new")); })] : [],
    rowKey: (q) => q.number, onPick: null, onReorder: mayChange ? reorder : null,
    columns: [
      {
        key: "name",
        title: "Name",
        width: "13rem",
        cell: (q) => h(
          "div",
          { class: "summary-name-cell" },
          mayChange ? h("span", { class: "drag-handle", "aria-label": "Drag to reorder", title: "Drag to reorder" }, icon("grip")) : null,
          h("b", { class: "summary-name-text", title: q.name }, q.name),
        ),
      },
      {
        key: "settings",
        title: "Settings",
        cell: (q) => {
          const preset = q.preset ? q.preset.name : "—";
          const workflow = q.workflow ? (q.workflow.display_name || q.workflow.name) : "—";
          const workDir = q.work_directory || "Workspace default";
          const line = (labelText, value, { mono = false, soft = false } = {}) => h(
            "div",
            { class: "summary-line" },
            h("span", { class: "summary-label" }, `${labelText}:`),
            h("span", { class: ["summary-value", mono ? "mono" : "", soft ? "soft" : ""].filter(Boolean).join(" "), title: value }, value),
          );
          return h(
            "div",
            { class: "summary-lines" },
            line("Preset", preset, { soft: !q.preset }),
            line("Workflow", workflow, { soft: !q.workflow }),
            line("Work directory", workDir, { mono: Boolean(q.work_directory), soft: !q.work_directory }),
          );
        },
      },
      {
        key: "actions",
        title: "Actions",
        width: mayChange ? "4.5rem" : "2.5rem",
        icon: true,
        stop: true,
        cell: (q) => h("div", { class: "table-row-actions" },
          iconButton(mayChange ? "edit" : "eye", `${mayChange ? "Edit" : "View"} ${q.name}`, () => open(q), { class: "small" }),
          mayChange ? iconButton("trash", `Delete ${q.name}`, () => remove(q), { class: "small danger", disabled: view.total <= 1 || q.state === "running" }) : null,
        ),
      },
    ],
  });
  view.el.classList.add("summary-list");
  body.append(
    h("h1", { class: "sr-only" }, "Queues"),
    h("p", { class: "meta" }, "Queues run Tasks in the background for this Workspace."),
    view.el,
  );
  await view.load();
  if (!host.alive("queues")) return;
  host.watch({ workspace: workspace.name, areas: ["queues"] }, () => { view.load().catch(() => {}); });
}
