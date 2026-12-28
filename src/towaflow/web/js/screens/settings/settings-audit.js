import { api, isAbort } from "../../core/api.js";
import { when } from "../../core/format.js";
import { navigate, subRoute, systemSettingsRoute } from "../../core/router.js";
import { h, iconButton, toast } from "../../ui/dom.js";
import { createListView } from "../../ui/list-view.js";
import { pageHead, renderFormPage } from "../../ui/page-layout.js";

const listState = {};

export async function auditContent(host, itemId = null) {
  const listHash = systemSettingsRoute("audit");
  if (itemId !== null) {
    const goList = () => { navigate(listHash); };
    host.setCrumb(["Security log", `#${itemId}`]);
    let entry = null;
    try {
      entry = await api("GET", `/audit/${encodeURIComponent(itemId)}`);
    } catch (error) {
      if (isAbort(error)) return;
      toast(error.message, true);
      goList();
      return;
    }
    if (!host.alive("audit")) return;
    host.setCrumb(["Security log", entry.kind]);
    const el = h(
      "div",
      { class: "audit-details", "data-testid": "audit-details" },
      h("div", { class: "field" }, h("span", { class: "nm" }, "Event"), h("span", { class: "field-value" }, entry.kind)),
      h("div", { class: "field" }, h("span", { class: "nm" }, "Time"), h("span", { class: "field-value" }, when(entry.created_at))),
      h("div", { class: "field" }, h("span", { class: "nm" }, "Who"), h("span", { class: "field-value" }, entry.who)),
      h("div", { class: "field" }, h("span", { class: "nm" }, "Client"), h("span", { class: "field-value" }, entry.client || "—")),
      h(
        "div",
        { class: "field" },
        h("span", { class: "nm" }, "Detail"),
        h("pre", { class: "log" }, entry.detail === null || entry.detail === undefined ? "—" : JSON.stringify(entry.detail, null, 2)),
      ),
    );
    renderFormPage(host.body, listHash, { el }, entry.kind);
    return;
  }

  const open = (a) => { navigate(subRoute(listHash, a.id)); };
  const view = createListView({
    label: "Audit Log", path: () => "/audit", state: listState, defaultSort: "created_at", defaultOrder: "desc",
    searchPlaceholder: "Search audit log", empty: "Nothing yet.", emptyFound: "No record matches.",
    filters: [{ key: "period", kind: "period", label: "Period" }],
    rowKey: (a) => a.id, onPick: null,
    columns: [
      { key: "created_at", title: "Time", width: "12rem", sort: "created_at", firstOrder: "desc", cls: "mono soft", cell: (a) => when(a.created_at) },
      { key: "kind", title: "Event", sort: "kind", cell: (a) => h("b", null, a.kind.replaceAll("_", " ").replaceAll(".", " ")) },
      { key: "who", title: "Who", width: "9rem", sort: "who", narrow: false, cell: (a) => a.who },
      { key: "client", title: "Client", width: "7rem", sort: "client", narrow: false, cell: (a) => a.client || "—" },
      {
        key: "actions",
        title: "Actions",
        width: "3.5rem",
        icon: true,
        stop: true,
        cell: (a) => h("div", { class: "table-row-actions" },
          iconButton("eye", `View ${a.kind}`, () => open(a), { class: "small" }),
        ),
      },
    ],
  });
  host.body.append(
    pageHead("Security log"),
    h("p", { class: "meta" }, "History of actions in TowaFlow."),
    view.el,
  );
  await view.load();
  if (!host.alive("audit")) return;
  host.watch({ workspace: null, areas: ["audit"] }, () => { view.load().catch(() => {}); });
}
