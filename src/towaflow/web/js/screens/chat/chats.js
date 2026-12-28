import { navigate } from "../../core/router.js";
import { agoSpan, h, moreMenu, newButton, startInlineRename, toast } from "../../ui/dom.js";
import { watch } from "../../core/events.js";
import { createListView } from "../../ui/list-view.js";
import { chatMenuItems, renameChat } from "../../shell/chat-actions.js";
import { refreshChatList, setCrumb, shell } from "../../shell/shell.js";
import { can, currentWorkspace, listPath, workspaceUrl } from "../../core/state.js";

const choice = { q: "", filters: {} };

export async function chatsView() {
  const view = shell("chats");
  setCrumb(["Chats"]);

  const note = h("div", { class: "knote", hidden: true });
  /** @type {ReturnType<typeof createListView>} */
  let list;

  const refresh = () => {
    refreshChatList().catch(() => {});
    return list.load();
  };

  list = createListView({
    label: "Chats",
    pagination: "cursor",
    listClass: "chats-list page-padded",
    searchPlaceholder: "Search chats",
    state: choice,
    path: () => listPath(currentWorkspace, "chats"),
    fixed: () => ({ archive: "active" }),
    actions: can("user") ? [newButton(() => { navigate(workspaceUrl("chat")); })] : [],
    beforeTable: note,
    rowKey: (chat) => chat.number,
    rowAttrs: (chat) => ({ "data-chat-number": String(chat.number) }),
    onPick: (chat) => navigate(workspaceUrl("chat", chat.number)),
    empty: "No Chats yet.",
    emptyFound: (s) => `No Chats match “${(s.q || "").trim()}”.`,
    onError: (error) => toast(error.message, true),
    onLoaded: () => {
      const q = (choice.q || "").trim();
      note.hidden = !q;
      note.replaceChildren(...(q ? [h("span", null, `Results for “${q}”`)] : []));
    },
    columns: [
      {
        key: "title",
        title: "Title",
        cell: (chat) => h("span", { class: "chat-row-title" }, chat.title || `CHAT#${chat.number}`),
      },
      {
        key: "updated",
        title: "Updated",
        width: "9rem",
        narrow: false,
        cls: "soft",
        cell: (chat) => agoSpan(chat.updated_at),
      },
      {
        key: "actions",
        title: "Actions",
        width: "3rem",
        icon: true,
        stop: true,
        cls: "col-actions",
        headCls: "col-actions",
        cell: (chat, tr) => {
          if (!can("user")) return null;
          const onRename = () => {
            const titleEl = /** @type {HTMLElement | null} */ (tr.querySelector(".chat-row-title"));
            if (!titleEl) return;
            startInlineRename({
              target: titleEl,
              text: chat.title || `CHAT#${chat.number}`,
              label: "Chat title",
              onStart: () => tr.classList.add("is-renaming"),
              onSave: (value) => renameChat(chat, value, { onChanged: () => refreshChatList().catch(() => {}) }),
              onDone: ({ changed }) => {
                tr.classList.remove("is-renaming");
                if (changed) list.clearPendingPaint();
                else list.flushPaint();
              },
            });
          };
          return moreMenu(
            () => chatMenuItems(chat, { onRename, onChanged: refresh, showToast: true }),
            { ariaLabel: `More actions for CHAT#${chat.number}`, class: "iconbtn small" },
          );
        },
      },
    ],
  });

  view.replaceChildren(list.el);
  watch({ workspace: currentWorkspace, areas: ["chats"] }, () => list.load({ keep: true }));
  await list.load();
}
