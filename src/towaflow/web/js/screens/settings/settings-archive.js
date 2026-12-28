import { api, attempt } from "../../core/api.js";
import { navigate } from "../../core/router.js";
import { can, currentWorkspace, inWorkspace, loadWorkspaces, workspaceUrl } from "../../core/state.js";
import { clearChatDraftFor } from "../../shell/actions.js";
import { refreshChatList } from "../../shell/shell.js";
import { agoSpan, confirmDialog, h, toast } from "../../ui/dom.js";
import { createListView } from "../../ui/list-view.js";
import { openKnowledgeModal, typeLabel } from "../knowledge/knowledge-modal.js";
import { openTaskModal } from "../tasks/task-modal.js";

const PAGE_SIZE = 25;
const archiveState = { tab: null, q: "", filters: {} };

export async function archiveContent(host) {
  const body = host.body;
  body.replaceChildren();
  body.append(h("h1", { class: "sr-only" }, "Archive"), h("p", { class: "meta" }, "View and unarchive archived items."));

  const tabs = [];
  if (currentWorkspace) {
    tabs.push(["chats", "Chats"], ["tasks", "Tasks"]);
  }
  if (can("viewer", null)) {
    tabs.push(["knowledge", "Knowledge"], ["notes", "Notes"], ["workspaces", "Workspaces"]);
  }
  if (!tabs.length) {
    body.append(h("p", { class: "meta" }, "No archived items available."));
    return;
  }

  let activeTab = tabs.some(([k]) => k === archiveState.tab) ? archiveState.tab : tabs[0][0];
  archiveState.tab = activeTab;
  const tabBar = h("div", { class: "tabs", role: "tablist", "aria-label": "Archived items" });
  const listHost = h("div", { class: "archive-list-host" });
  const tabLabel = () => tabs.find(([k]) => k === activeTab)?.[1] || "Items";

  /** @type {ReturnType<typeof createListView> | null} */
  let list = null;

  const reloadList = (keep = false) => list?.load(keep ? { keep: true } : undefined).catch(() => {});

  const unarchiveItem = async (tab, item) => {
    if (tab === "chats") {
      const res = await attempt(() =>
        api("PATCH", inWorkspace(currentWorkspace, "chats", item.number), { archived: false }),
      );
      if (res !== undefined) {
        toast("Chat unarchived");
        refreshChatList().catch(() => {});
        await list?.load();
      }
    } else if (tab === "tasks") {
      const res = await attempt(() =>
        api("PATCH", inWorkspace(currentWorkspace, "tasks", item.number), { archived: false }),
      );
      if (res !== undefined) {
        toast("Task unarchived");
        await list?.load();
      }
    } else if (tab === "workspaces") {
      const res = await attempt(() =>
        api("PATCH", `/workspaces/${encodeURIComponent(item.name)}`, { archived: false }),
      );
      if (res !== undefined) {
        toast("Workspace unarchived");
        await loadWorkspaces().catch(() => {});
        await list?.load();
      }
    } else {
      const res = await attempt(() => api("PATCH", `/knowledge/${item.id}`, { archived: false }));
      if (res !== undefined) {
        toast("Unarchived");
        await list?.load();
      }
    }
  };

  const deleteItem = (tab, item) => {
    if (tab === "chats") {
      confirmDialog(
        "Delete this Chat?",
        async () => {
          const res = await attempt(() => api("DELETE", inWorkspace(currentWorkspace, "chats", item.number)));
          if (res !== undefined) {
            clearChatDraftFor(currentWorkspace, item.number);
            toast("Chat deleted");
            refreshChatList().catch(() => {});
            await list?.load();
          }
        },
        { detail: "This cannot be undone.", ok: "Delete", tone: "danger" },
      );
    } else if (tab === "tasks") {
      confirmDialog(
        "Delete this Task?",
        async () => {
          const res = await attempt(() => api("DELETE", inWorkspace(currentWorkspace, "tasks", item.number)));
          if (res !== undefined) {
            toast("Task deleted");
            await list?.load();
          }
        },
        { detail: "This cannot be undone.", ok: "Delete", tone: "danger" },
      );
    } else if (tab === "knowledge" || tab === "notes") {
      confirmDialog(
        "Delete this Knowledge item?",
        async () => {
          const res = await attempt(() => api("DELETE", `/knowledge/${item.id}`));
          if (res !== undefined) {
            toast("Knowledge deleted");
            await list?.load();
          }
        },
        { detail: "This cannot be undone.", ok: "Delete", tone: "danger" },
      );
    }
  };

  const titleTextFor = (tab, item) => {
    if (tab === "chats") return item.title || `CHAT#${item.number}`;
    if (tab === "tasks") return item.title || `TASK#${item.number}`;
    if (tab === "workspaces") return item.display_name || item.name;
    return item.title;
  };

  const mayManageFor = (tab, item) =>
    tab === "workspaces"
      ? can("user", item.name)
      : tab === "chats" || tab === "tasks"
        ? can("user")
        : can("user", null);

  const onPickFor = (tab) => {
    if (tab === "chats") return (item) => navigate(workspaceUrl("chat", item.number));
    if (tab === "tasks") return (item) => openTaskModal(item, { onChanged: () => reloadList(true) });
    if (tab === "knowledge" || tab === "notes") {
      return (item) => openKnowledgeModal({ id: item.id, onChanged: () => reloadList(true) });
    }
    return null;
  };

  const columnsFor = (tab) => {
    const cols = [
      {
        key: "title",
        title: "Title",
        cell: (item) => h("span", { class: "title-text" }, titleTextFor(tab, item)),
      },
    ];
    if (tab === "knowledge") {
      cols.push({
        key: "type",
        title: "Type",
        width: "9rem",
        narrow: false,
        cls: "soft",
        cell: (item) => typeLabel(item.type),
      });
    } else if (tab === "workspaces") {
      cols.push({
        key: "name",
        title: "Name",
        width: "11rem",
        narrow: false,
        cls: "mono soft",
        cell: (item) => item.name,
      });
    }
    cols.push(
      {
        key: "updated",
        title: "Updated",
        width: "9rem",
        narrow: false,
        cls: "soft",
        cell: (item) => agoSpan(item.updated_at),
      },
      {
        key: "actions",
        title: "Actions",
        width: tab === "workspaces" ? "7.5rem" : "12.5rem",
        srTitle: true,
        stop: true,
        cls: "col-actions",
        headCls: "col-actions",
        cell: (item) => {
          if (!mayManageFor(tab, item)) return null;
          return h(
            "div",
            { class: "table-row-actions buttons" },
            h("button", { type: "button", class: "btn small", onclick: () => unarchiveItem(tab, item) }, "Unarchive"),
            tab !== "workspaces"
              ? h("button", { type: "button", class: "btn small danger", onclick: () => deleteItem(tab, item) }, "Delete")
              : null,
          );
        },
      },
    );
    return cols;
  };

  const mountList = () => {
    const tab = activeTab;
    list = createListView({
      label: "Archived items",
      pagination: "cursor",
      pageSize: PAGE_SIZE,
      searchPlaceholder: "Search archived items",
      state: archiveState,
      beforeTable: tabBar,
      rowKey: (item) => `${tab}:${item.id ?? item.number ?? item.name}`,
      onPick: onPickFor(tab),
      empty: () => `No archived ${tabLabel()} yet.`,
      emptyFound: () => `No archived ${tabLabel()} match.`,
      onError: (error) => toast(error.message, true),
      fetchPage: async ({ state, append, cursor, page, size, signal }) => {
        const ws = encodeURIComponent(currentWorkspace || "");
        const q = (state.q || "").trim();
        if (tab === "chats") {
          const params = new URLSearchParams({ archive: "archived", limit: String(size) });
          if (q) params.set("q", q);
          if (append && cursor) params.set("cursor", cursor);
          const res = await api("GET", `/workspaces/${ws}/chats?${params}`, undefined, { signal });
          if (!host.alive("archive")) return null;
          return {
            items: res.items || [],
            hasMore: Boolean(res.page_info?.has_more),
            nextCursor: res.page_info?.next_cursor || null,
          };
        }
        if (tab === "tasks" || tab === "workspaces") {
          const pageNum = append ? page : 1;
          const params = new URLSearchParams({
            archive: "archived",
            page: String(pageNum),
            page_size: String(size),
          });
          if (q) params.set("q", q);
          const url = tab === "tasks" ? `/workspaces/${ws}/tasks?${params}` : `/workspaces?${params}`;
          const res = await api("GET", url, undefined, { signal });
          if (!host.alive("archive")) return null;
          return {
            items: res.items || [],
            hasMore: pageNum < (res.total_pages || 1),
            nextPage: pageNum + 1,
          };
        }
        const params = new URLSearchParams({ archive: "archived", limit: String(size) });
        if (q) params.set("q", q);
        if (tab === "notes") {
          params.append("type", "note");
        } else {
          for (const t of ["task", "instruction", "preset"]) params.append("type", t);
        }
        if (append && cursor) params.set("cursor", cursor);
        const res = await api("GET", `/knowledge?${params}`, undefined, { signal });
        if (!host.alive("archive")) return null;
        return {
          items: res.items || [],
          hasMore: Boolean(res.page_info?.has_more),
          nextCursor: res.page_info?.next_cursor || null,
        };
      },
      columns: columnsFor(tab),
    });
    listHost.replaceChildren(list.el);
  };

  const renderTabs = () => {
    tabBar.replaceChildren(
      ...tabs.map(([key, label]) =>
        h(
          "button",
          {
            type: "button",
            role: "tab",
            "aria-selected": String(key === activeTab),
            onclick: () => {
              if (key === activeTab) return;
              activeTab = key;
              archiveState.tab = key;
              renderTabs();
              mountList();
              list?.load();
            },
          },
          label,
        ),
      ),
    );
  };

  renderTabs();
  mountList();
  body.append(listHost);
  await list?.load();
  if (!host.alive("archive")) return;

  if (currentWorkspace) {
    host.watch({ workspace: currentWorkspace, areas: ["chats", "tasks"] }, () => {
      if (activeTab === "chats" || activeTab === "tasks") reloadList(true);
    });
  }
  host.watch({ workspace: null, areas: ["knowledge"] }, () => {
    if (activeTab === "knowledge" || activeTab === "notes") reloadList(true);
  });
  host.watch({ workspace: "*", areas: ["workspaces"] }, () => {
    if (activeTab === "workspaces") reloadList(true);
  });
}
