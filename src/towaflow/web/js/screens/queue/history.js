import { api, attempt, registerStopper } from "../../core/api.js";
import { historyJobRoute, navigate } from "../../core/router.js";
import { watchNow } from "../../core/events.js";
import { createListView } from "../../ui/list-view.js";
import { label } from "../../core/common.js";
import { agoSpan, confirmDialog, h, iconButton, statusPill, toast } from "../../ui/dom.js";
import { setRight } from "../../shell/right-panel.js";
import { shell } from "../../shell/shell.js";
import { can, currentWorkspace, inWorkspace, listPath } from "../../core/state.js";

const FILTERS = [["completed", "Completed"], ["failed", "Failed"], ["cancelled", "Cancelled"]];

// Run History: finished Jobs in the Workspace, newest first.
// Selecting a Job navigates to the full-page Job Detail screen (`#/w/<ws>/history/<job>/task`).
const listState = {};  // kept across returns from Job Detail (page, sort, search, filters)
let listWorkspace = null;
let listScrollTop = 0;

export async function historyView() {
  const view = shell("history");
  setRight({ ariaLabel: "Job details", open: false });

  if (listWorkspace !== currentWorkspace) {
    listWorkspace = currentWorkspace;
    listScrollTop = 0;
  }

  const main = h("section", { class: "screen page-padded", "aria-label": "Run History" });
  view.replaceChildren(main);

  const mayDelete = can("user");
  const pick = (job) => {
    listScrollTop = view.scrollTop;
    navigate(historyJobRoute(currentWorkspace, job.number, "task"));
  };
  const statusCell = (job) => [
    h("span", { class: `dot s-${job.state} narrow-only`, "data-testid": "status-dot", "aria-hidden": "true" }),
    h("span", { class: "narrow-hide", "data-testid": "status-pill-wrap" }, statusPill(job.state)),
    h("span", { class: "sr-only" }, label(job.state)),
  ];

  // A finished Job is deleted with its chat messages; the Task keeps showing its latest remaining Job.
  function deleteJob(job) {
    confirmDialog("Delete this Job?", async () => {
      if (await attempt(() => api("DELETE", inWorkspace(currentWorkspace, "jobs", job.number))) === undefined) return;
      toast("Job deleted");
      await list.load();
    }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
  }

  const list = createListView({
    label: "Run History", path: () => listPath(currentWorkspace, "jobs"), state: listState, defaultSort: "finished_at", defaultOrder: "desc",
    searchPlaceholder: "Search jobs", empty: "No finished Jobs yet.", emptyFound: "No Jobs match.",
    filters: [{ key: "state", kind: "multi", label: "Filter by status", param: "state", options: FILTERS }],
    fixed: () => ({ scope: "finished" }),
    rowKey: (j) => j.number, onPick: pick,
    columns: [
      { key: "number", title: "Job", width: "4.5rem", sort: "number", firstOrder: "desc", cls: "soft", cell: (j) => `#${j.number}` },
      { key: "title", title: "Title", sort: "title", cell: (j) => j.task_title },
      { key: "status", title: "Status", width: "8.5rem", sort: "state", cell: statusCell },
      { key: "finished_at", title: "Completed", width: "8.5rem", sort: "finished_at", firstOrder: "desc", narrow: false, cls: "soft",
        cell: (j) => agoSpan(j.finished_at) },
      ...(mayDelete ? [{
        key: "actions",
        title: "Actions",
        width: "3.5rem",
        icon: true,
        stop: true,
        cell: (j) => h("div", { class: "table-row-actions" },
          iconButton("trash", `Delete Job #${j.number}`, () => deleteJob(j), { class: "small danger" }),
        ),
      }] : []),
    ],
  });
  main.replaceChildren(h("div", { class: "qv", "data-testid": "run-history-view" }, h("h1", { class: "sr-only" }, "Run History"), list.el));

  const onScroll = () => { listScrollTop = view.scrollTop; };
  view.addEventListener("scroll", onScroll, { passive: true });
  registerStopper(() => view.removeEventListener("scroll", onScroll));

  let restoredScroll = false;
  async function refresh() {
    await list.load();
    if (!restoredScroll && listScrollTop > 0 && view.isConnected) {
      restoredScroll = true;
      requestAnimationFrame(() => { view.scrollTop = listScrollTop; });
    }
  }
  watchNow({ workspace: currentWorkspace, areas: ["jobs"] }, refresh);
}
