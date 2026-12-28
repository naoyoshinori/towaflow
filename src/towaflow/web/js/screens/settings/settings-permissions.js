import { api, attempt } from "../../core/api.js";
import { when } from "../../core/format.js";
import { can } from "../../core/state.js";
import { confirmDialog, h, iconButton, toast } from "../../ui/dom.js";
import { createListView } from "../../ui/list-view.js";

const permissionsListStates = {};

// The rules this Workspace answers permission requests with: a request that matches one is allowed once without a card
// and recorded in the Audit Log. Rules are added by "Allow always" on a permission card and removed here.
const KIND_LABELS = {
  mcp: "MCP",
  read: "Read",
  search: "Search",
  edit: "Edit",
  delete: "Delete",
  move: "Move",
  execute: "Command",
  fetch: "Fetch",
  think: "Think",
  other: "Other",
};

export async function permissionsContent(host, workspace) {
  const body = host.body;
  const mayChange = can("user", workspace.name);
  const base = `/workspaces/${encodeURIComponent(workspace.name)}/permissions`;
  const removeRule = (rule) => confirmDialog(
    "Delete this permission?",
    async () => {
      if ((await attempt(() => api("DELETE", `${base}/${rule.id}`))) !== undefined) {
        toast("Permission deleted");
        await list.load();
      }
    },
    { detail: "This cannot be undone. The Agent will ask again next time.", ok: "Delete", tone: "danger" },
  );
  const list = createListView({
    label: "Permissions",
    path: () => base,
    state: (permissionsListStates[workspace.name] ||= {}),
    defaultSort: "created_at",
    defaultOrder: "desc",
    searchPlaceholder: "Search permissions",
    listClass: "permission-rules",
    tableId: "permission-rules",
    emptyRowId: "permission-rules-empty",
    empty: 'No saved permission rules. Choose "Allow always" on a permission card to add one.',
    emptyFound: "No permission rule matches.",
    rowKey: (rule) => rule.id,
    rowAttrs: (rule) => ({ "data-rule": rule.id }),
    onPick: null,
    columns: [
      { key: "kind", title: "Type", width: "9rem", sort: "kind", cell: (rule) => KIND_LABELS[rule.kind] || rule.kind },
      { key: "label", title: "Permission", sort: "label", cls: "wrap", cell: (rule) => h("b", null, rule.label) },
      { key: "created_at", title: "Added", width: "12rem", sort: "created_at", firstOrder: "desc", narrow: false, cls: "mono soft", cell: (rule) => when(rule.created_at) },
      ...(mayChange ? [{
        key: "actions",
        title: "Actions",
        width: "3.5rem",
        icon: true,
        stop: true,
        cell: (rule) => h("div", { class: "table-row-actions" },
          iconButton("trash", `Delete ${rule.label}`, () => removeRule(rule), { class: "small danger" }),
        ),
      }] : []),
    ],
  });
  body.append(
    h("h1", { class: "sr-only" }, "Permissions"),
    h("p", { class: "meta" }, "Permissions you always allow are approved automatically in this Workspace."),
    ...(mayChange ? [] : [h("p", { class: "meta" }, "This credential does not allow changing this.")]),
    list.el,
  );
  await list.load();
  if (!host.alive("permissions")) return;
  host.watch({ workspace: workspace.name, areas: ["workspaces"] }, () => { list.load().catch(() => {}); });
}
