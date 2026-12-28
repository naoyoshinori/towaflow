import { api, isAbort } from "../core/api.js";
import { currentHash, navigate } from "../core/router.js";
import { h, icon, toast } from "../ui/dom.js";
import { watchNow } from "../core/events.js";
import { remove, renderNotificationCard, showTemp } from "./notices.js";
import {
  AUTO_MS,
  describeNotification,
  filterNotifications,
  matchesTargetHash,
  mayDismissNotification,
  notificationTargetPrefix,
  pruneTrackedIds,
  selectPopupNotices,
} from "./notifications-logic.js";
import { backgroundAutomation, can, currentWorkspace, workspaceQueues } from "../core/state.js";
import { openWorkspaceSettingsFor, openSystemSettings } from "./actions.js";

export { AUTO_MS };

const openIssue = (workspace, issue, source = null) => {
  if (issue.hash) {
    navigate(issue.hash);
  } else if (issue.system) {
    const itemId = issue.item ?? (source?.type === "workspace" ? source.workspace_name : null);
    openSystemSettings(issue.system, itemId);
  } else {
    const itemId = issue.item ?? (source?.type === "queue" ? source.queue_number : null);
    openWorkspaceSettingsFor(workspace, issue.settings, itemId);
  }
};

export function describe(item) {
  return describeNotification(item, { workspaceQueues, currentWorkspace, onOpenIssue: openIssue });
}

// Page-session RAM state (preserved across SPA route/workspace transitions, reset on reload).
const closed = new Set();     // state notification IDs closed from the floating area
const announced = new Set();  // event notification IDs already seen in this page session
let initialized = false;

export const closeNotice = (id) => { closed.add(id); };

function forget(allItems) {
  const active = new Set(allItems.map((item) => item.id));
  for (const id of [...closed]) if (!active.has(id)) closed.delete(id);
  const { remaining, changed } = pruneTrackedIds(announced, active);
  if (changed) {
    announced.clear();
    for (const id of remaining) announced.add(id);
  }
}

export function popupNotices(items, workspace, hash = currentHash()) {
  if (hash) {
    for (const item of items) {
      if (item.dismiss_policy === "user" && matchesTargetHash(hash, notificationTargetPrefix(item))) {
        remove(`event:${item.id}`);
      }
    }
  }
  return selectPopupNotices(items, {
    closedIds: closed,
    workspace,
    hash,
    workspaceQueues,
    onOpenIssue: openIssue,
    onClose: closeNotice,
  });
}

const mayDismiss = (item) => mayDismissNotification(item, can);

export function notificationBell({ onChange = (_items) => {}, onToggle = (_open) => {} } = {}) {
  let items = [];  // active notifications visible in the current Workspace (plus system-wide)
  let total = 0;
  let panel = null;
  const count = h("span", { class: "notif-count", "aria-hidden": "true", hidden: true });
  const button = h("button", {
    type: "button",
    class: "iconbtn notif-btn",
    "aria-haspopup": "dialog",
    "aria-expanded": "false",
    onclick: () => (panel ? close(true) : open()),
  }, icon("bell"), count);

  function paintButton() {
    count.hidden = total === 0;
    count.textContent = total > 99 ? "99+" : String(total);
    const summary = total ? `Notifications, ${total} active` : "Notifications";
    button.setAttribute("aria-label", summary);
    button.title = summary;
  }

  async function dismiss(item) {
    try {
      await api("POST", `/notifications/${item.id}/dismiss`);
    } catch (error) {
      if (!isAbort(error)) toast(error.message || "The notification could not be dismissed.", true);
      return;
    }
    remove(`event:${item.id}`);
    await refresh();
    if (panel) (panel.querySelector(".notif-main, .notif-dismiss") || panel).focus();
  }

  function announce(item) {
    if (matchesTargetHash(currentHash(), notificationTargetPrefix(item))) return;
    const view = describe(item);
    const createdAt = item.created_at ? Date.parse(item.created_at) : NaN;
    showTemp({
      key: `event:${item.id}`,
      severity: item.severity || "info",
      text: view.text,
      href: view.href,
      createdAt: Number.isNaN(createdAt) ? Date.now() : createdAt,
      createdAtIso: item.created_at || null,
      dismissible: mayDismiss(item),
      closeTitle: "Dismiss",
      closeLabel: `Dismiss: ${view.text}`,
      onDismiss: () => dismiss(item),
    }, AUTO_MS);
  }

  function presentEvents(allItems, visibleItems) {
    forget(allItems);
    const visibleIds = new Set(visibleItems.map((item) => item.id));
    for (const id of announced) if (!visibleIds.has(id)) remove(`event:${id}`);
    if (!initialized) {
      initialized = true;
      for (const item of allItems) {
        if (item.dismiss_policy === "user") announced.add(item.id);
      }
      return;
    }
    for (const item of visibleItems) {
      if (item.dismiss_policy === "user" && !announced.has(item.id)) {
        announced.add(item.id);
        announce(item);
      }
    }
  }

  function row(item) {
    const view = describe(item);
    const closeButton = item.dismiss_policy === "user" && mayDismiss(item)
      ? h("button", { type: "button", class: "iconbtn small notif-dismiss", title: "Dismiss", "aria-label": `Dismiss: ${view.text}`, onclick: () => dismiss(item) }, "×")
      : null;
    return renderNotificationCard({
      tag: "li",
      className: `notif ${item.severity}`,
      attrs: { "data-kind": item.kind },
      severity: item.severity,
      text: view.text,
      createdAtIso: item.created_at || null,
      href: view.href || null,
      onClick: view.href ? () => close(false) : view.open ? () => { close(false); view.open(); } : null,
      closeButton,
    });
  }

  function paintPanel() {
    if (!panel) return;
    panel.querySelector(".notif-list").replaceChildren(...(items.length ? items.map(row) : [h("li", { class: "notif-empty" }, "No notifications.")]));
  }

  const onKey = (event) => { if (event.key === "Escape") { event.preventDefault(); close(true); } };
  const onOutside = (event) => { if (panel && !panel.contains(event.target) && !button.contains(event.target)) close(false); };
  const onLeave = (event) => { if (panel && event.relatedTarget && !panel.contains(event.relatedTarget) && event.relatedTarget !== button) close(false); };

  function open() {
    panel = h("div", { class: "notif-panel", role: "dialog", "aria-label": "Notifications", tabindex: "-1", onfocusout: onLeave },
      h("ul", { class: "notif-list" }));
    document.body.append(panel);
    const box = button.getBoundingClientRect();
    const header = button.closest(".panel-header")?.getBoundingClientRect();
    panel.style.top = `${Math.max(box.bottom + 6, header ? header.bottom + 4 : 0)}px`;
    panel.style.right = `${Math.max(8, window.innerWidth - box.right)}px`;
    button.setAttribute("aria-expanded", "true");
    onToggle(true);
    paintPanel();
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onOutside, true);
    window.addEventListener("resize", closeQuietly);
    (panel.querySelector(".notif-main") || panel).focus();
    refresh();
  }
  const closeQuietly = () => close(false);

  function close(refocus) {
    if (!panel) return;
    panel.remove(); panel = null;
    document.removeEventListener("keydown", onKey, true);
    document.removeEventListener("pointerdown", onOutside, true);
    window.removeEventListener("resize", closeQuietly);
    button.setAttribute("aria-expanded", "false");
    onToggle(false);
    if (refocus && button.isConnected) button.focus();
  }

  // One read at a time; a refresh requested while one is in flight triggers one trailing pass.
  let refreshing = false;
  let refreshDirty = false;
  async function refresh() {
    if (refreshing) { refreshDirty = true; return; }
    refreshing = true;
    try {
      do {
        refreshDirty = false;
        try {
          const found = await api("GET", "/notifications", undefined, { persistent: true });
          if (!button.isConnected) { close(false); return; }
          const allItems = found.items || [];
          items = filterNotifications(allItems, { workspace: currentWorkspace, automationEnabled: backgroundAutomation() });
          total = items.length;
          paintButton();
          paintPanel();
          onChange(items);
          presentEvents(allItems, items);
        } catch (_) { /* keep the last reading; the next change or reconnect reads again */ }
      } while (refreshDirty);
    } finally {
      refreshing = false;
    }
  }

  paintButton();
  return {
    element: button,
    start() {
      return watchNow({ workspace: null, areas: ["notifications"] }, refresh);
    },
    close: () => close(false),
  };
}
