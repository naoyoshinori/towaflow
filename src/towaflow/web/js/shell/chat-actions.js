import { api, attempt } from "../core/api.js";
import { chatNumberFromHash, navigate } from "../core/router.js";
import { currentWorkspace, inWorkspace, workspaceUrl } from "../core/state.js";
import { confirmDialog, toast } from "../ui/dom.js";
import { clearChatDraftFor } from "./actions.js";

/**
 * @param {{ number: number, title?: string | null, pinned_at?: string | null }} chat
 * @param {{ onChanged?: () => any }} [options]
 */
export async function pinChat(chat, { onChanged } = {}) {
  if (
    await attempt(() =>
      api("PATCH", inWorkspace(currentWorkspace, "chats", chat.number), {
        pinned: !chat.pinned_at,
      }),
    )
  ) {
    await onChanged?.();
  }
}

/**
 * @param {{ number: number, title?: string | null }} chat
 * @param {string} title
 * @param {{ onChanged?: () => any }} [options]
 * @returns {Promise<boolean>}
 */
export async function renameChat(chat, title, { onChanged } = {}) {
  const saved = await attempt(() =>
    api("PATCH", inWorkspace(currentWorkspace, "chats", chat.number), { title }),
  );
  if (!saved) return false;
  chat.title = title;
  await onChanged?.();
  return true;
}

/**
 * @param {{ number: number }} chat
 * @param {{ onChanged?: () => any, showToast?: boolean }} [options]
 */
export function archiveChat(chat, { onChanged, showToast = false } = {}) {
  confirmDialog(
    "Archive this Chat?",
    async () => {
      if (
        !(await attempt(() =>
          api("PATCH", inWorkspace(currentWorkspace, "chats", chat.number), { archived: true }),
        ))
      ) {
        return;
      }
      if (showToast) toast("Archived");
      if (chatNumberFromHash() === String(chat.number)) navigate(workspaceUrl("chat"));
      await onChanged?.();
    },
    { ok: "Archive", tone: "primary" },
  );
}

/**
 * @param {{ number: number }} chat
 * @param {{ onChanged?: () => any, showToast?: boolean }} [options]
 */
export function deleteChat(chat, { onChanged, showToast = false } = {}) {
  confirmDialog(
    "Delete this Chat?",
    async () => {
      const deleted = await attempt(() =>
        api("DELETE", inWorkspace(currentWorkspace, "chats", chat.number)),
      );
      if (deleted === undefined) return false;
      clearChatDraftFor(currentWorkspace, chat.number);
      if (showToast) toast("Chat deleted");
      if (chatNumberFromHash() === String(chat.number)) navigate(workspaceUrl("chat"));
      await onChanged?.();
      return true;
    },
    { detail: "This cannot be undone.", ok: "Delete", tone: "danger" },
  );
}

/**
 * Shared action menu items for Chat rows in both the left panel and the Chats list screen.
 *
 * @param {{ number: number, title?: string | null, pinned_at?: string | null }} chat
 * @param {{
 *   onRename: () => void,
 *   onChanged?: () => any,
 *   showToast?: boolean,
 * }} options
 */
export function chatMenuItems(chat, { onRename, onChanged, showToast = false }) {
  return [
    { text: chat.pinned_at ? "Unpin" : "Pin", onclick: () => pinChat(chat, { onChanged }) },
    { text: "Rename", onclick: () => onRename() },
    { text: "Archive", dividerBefore: true, onclick: () => archiveChat(chat, { onChanged, showToast }) },
    { text: "Delete", danger: true, onclick: () => deleteChat(chat, { onChanged, showToast }) },
  ];
}
