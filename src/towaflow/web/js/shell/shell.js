import { api, apiItems, attempt, registerStopper, stopWatching } from "../core/api.js";
import { createLatestGuard } from "../core/async.js";
import { agentsRoute, chatNumberFromHash, currentHash, isNewChatHash, knowledgeRoute, navigate, workspaceRoute } from "../core/router.js";
import { onConnection, watch } from "../core/events.js";
import { app, brandLogo, closePopup, confirmDialog, h, icon, moreMenu, openFlyoutMenu, startInlineRename } from "../ui/dom.js";
import { createDeferredRenderer } from "../ui/redraw-guard.js";
import { navActionRow, navFoldGroup, navItem, navLink, navSection } from "./nav.js";
import { setPopupHost, setPopupsSuspended, setServerPopup, setStatePopups } from "./notices.js";
import { notificationBell, popupNotices } from "./notifications.js";
import { applyPanels, closeRightPanel, openFoldedOnClick, panelGrip, panelToggle } from "./panel-controls.js";
import { createRightPanel, setTailSink } from "./right-panel.js";
import { openSettingsMenu } from "./actions.js";
import { chatMenuItems, renameChat } from "./chat-actions.js";
import { backgroundAutomation, can, loadPreferences, currentWorkspace, inWorkspace, listPath, workspaceQueues, workspaceUrl, workspaces, setWorkspaceQueues, setWorkspaces } from "../core/state.js";

export const leftLink = navLink;

// The Chats of the selected Workspace live in the left panel: New and the list of active Chats.

let queueListNode = null;

export function openChatNumber() { return chatNumberFromHash(); }

const onNewChatScreen = () => isNewChatHash();

// New Chat opens the empty Chat screen; Pinned lists the pinned Chats (hidden while there are none) and Chats the
// others, the most recently active first.
export let chatListNode = null;
let pinnedListNode = null;
let pinnedSectionNode = null;
let chatVisibleLimit = 5;
let chatListWorkspace = null;
let latestChatList = null;
const chatListGuard = createLatestGuard();
const CHAT_PAGE_STEP = 5;
const CHAT_PANEL_MAX = 20;

export function newChatLink() {
  return can("user") ? leftLink(workspaceUrl("chat"), "New Chat", onNewChatScreen(), "new-chat", "nav-row--new-chat") : null;
}

export function pinnedSection() {
  pinnedListNode = h("div", { class: "nav-group-items", role: "list" });
  pinnedSectionNode = navFoldGroup({ key: "pinned", title: "Pinned", icon: "pin", list: pinnedListNode });
  pinnedSectionNode.hidden = true;
  return pinnedSectionNode;
}

export function chatsSection() {
  chatListNode = h("div", { class: "nav-group-items", role: "list" });
  return navFoldGroup({ key: "chats", title: "Recent", icon: "chat", list: chatListNode });
}


export async function refreshChatList() {
  if (!chatListNode || !currentWorkspace) return;
  const token = chatListGuard.next();
  const targetWorkspace = currentWorkspace;
  if (chatListWorkspace !== targetWorkspace) {
    chatListWorkspace = targetWorkspace;
    chatVisibleLimit = CHAT_PAGE_STEP;
  }
  // The server orders the Chats, the most recently active first; Pinned and Chats are asked for apart, both for the
  // active ones. Chats shows up to 20 recent items in increments of 5, with "Show all" opening the center list view.
  const base = `${listPath(targetWorkspace, "chats")}?archive=active`;
  const [pinnedRes, othersRes] = await Promise.all([
    api("GET", `${base}&limit=200&pinned=true`, undefined, { persistent: true }),
    api("GET", `${base}&limit=${CHAT_PANEL_MAX}&pinned=false`, undefined, { persistent: true }),
  ]);
  if (!chatListGuard.isCurrent(token) || currentWorkspace !== targetWorkspace || !chatListNode) return;
  latestChatList = {
    targetWorkspace,
    pinned: pinnedRes.items || [],
    others: (othersRes.items || []).slice(0, CHAT_PANEL_MAX),
  };
  chatListRenderer.run();
}

function paintChatList() {
  if (!latestChatList || !chatListNode || currentWorkspace !== latestChatList.targetWorkspace) return;
  const { targetWorkspace, pinned, others } = latestChatList;
  const open = openChatNumber();
  const onChatsList = currentHash() === workspaceRoute(targetWorkspace, "chats");
  const stateIcon = (c) => {
    const state = c.runtime?.state;
    if (state === "running" || state === "waiting_input") {
      return h("span", { class: "nav-running-dot nav-state", role: "img", "aria-label": "Running" });
    }
    return null;
  };
  const refreshChats = () => refreshChatList().catch(() => {});
  const row = (c) => {
    const label = c.title || `CHAT#${c.number}`;
    return renamableNavItem({
      href: workspaceUrl("chat", c.number),
      text: label,
      current: String(c.number) === open,
      suffix: stateIcon(c),
      renameLabel: "Chat title",
      moreAriaLabel: `More actions for CHAT#${c.number}`,
      renderer: chatListRenderer,
      onSave: (value) => renameChat(c, value, { onChanged: refreshChats }),
      menuItems: (onRename) => chatMenuItems(c, { onRename, onChanged: refreshChats }),
    });
  };
  const renderOthers = () => {
    const shown = others.slice(0, chatVisibleLimit);
    const items = shown.map(row);
    if (others.length > chatVisibleLimit && chatVisibleLimit < CHAT_PANEL_MAX) {
      items.push(navActionRow({
        text: "Show more",
        onclick: () => {
          chatVisibleLimit = Math.min(CHAT_PANEL_MAX, chatVisibleLimit + CHAT_PAGE_STEP);
          renderOthers();
        },
      }));
    }
    items.push(navActionRow({ href: workspaceUrl("chats"), text: "Show all", current: onChatsList }));
    chatListNode.replaceChildren(...items);
  };
  if (pinnedListNode) pinnedListNode.replaceChildren(...pinned.map(row));
  if (pinnedSectionNode) pinnedSectionNode.hidden = !pinned.length;
  renderOthers();
}

function renamableNavItem({
  href,
  text,
  current,
  suffix,
  renameLabel,
  moreAriaLabel,
  renderer,
  onSave,
  menuItems,
}) {
  /** @type {HTMLElement | null} */
  let itemEl = null;
  const onRename = () => {
    const target = /** @type {HTMLElement | null} */ (itemEl?.querySelector(".t"));
    if (!target || !itemEl) return;
    startInlineRename({
      target,
      text,
      label: renameLabel,
      onStart: () => itemEl?.classList.add("is-renaming"),
      onSave,
      onDone: ({ changed }) => {
        itemEl?.classList.remove("is-renaming");
        if (changed) renderer.clear();
        else renderer.flush();
      },
    });
  };
  itemEl = navItem({
    href,
    text,
    current,
    suffix,
    actions: can("user")
      ? moreMenu(() => menuItems(onRename), { ariaLabel: moreAriaLabel, class: "iconbtn nav-row-more" })
      : null,
  });
  const link = itemEl.querySelector(".nav-row-link");
  link?.addEventListener("click", (e) => {
    if (itemEl?.classList.contains("is-renaming")) e.preventDefault();
  });
  return itemEl;
}

const chatListRenderer = createDeferredRenderer(() => leftPanelNode, paintChatList);

async function renameQueue(queue, name) {
  const saved = await attempt(() =>
    api("PATCH", inWorkspace(currentWorkspace, "queues", queue.number), { name }),
  );
  if (!saved) return false;
  queue.name = name;
  setWorkspaceQueues((await api("GET", listPath(currentWorkspace, "queues"))).items);
  await refreshQueueList();
  return true;
}

async function deleteQueue(queue) {
  confirmDialog("Delete this Queue?", async () => {
    const deleted = await attempt(() => api("DELETE", inWorkspace(currentWorkspace, "queues", queue.number)));
    if (deleted === undefined) return false;
    setWorkspaceQueues((await api("GET", listPath(currentWorkspace, "queues"))).items);
    await refreshQueueList();
    if (currentHash() === workspaceUrl("queue", queue.number)) navigate(workspaceUrl("tasks"));
    return true;
  }, { detail: "This cannot be undone. Jobs registered in this queue will be unlinked from the queue.", ok: "Delete", tone: "danger" });
}

let queueActive = null;

function paintQueueList() {
  if (!queueListNode || !currentWorkspace) return;
  const active = queueActive;
  const stateIcon = (q) => {
    if (q.state === "running") {
      return h("span", { class: "nav-running-dot nav-state", role: "img", "aria-label": "Running" });
    }
    return null;
  };
  // Whether a Queue may be deleted is decided by the server, which says why not.
  const rows = workspaceQueues.map((q) => renamableNavItem({
    href: workspaceUrl("queue", q.number),
    text: q.name,
    current: active === `queue:${q.number}`,
    suffix: stateIcon(q),
    renameLabel: "Queue name",
    moreAriaLabel: `More actions for ${q.name}`,
    renderer: queueListRenderer,
    onSave: (value) => renameQueue(q, value),
    menuItems: (onRename) => [
      { text: "Rename", onclick: () => onRename() },
      { text: "Delete", danger: true, dividerBefore: true, onclick: () => deleteQueue(q) },
    ],
  }));
  queueListNode.replaceChildren(...(rows.length ? rows : [h("div", { class: "nav-note" }, "No queues yet.")]));
}

const queueListRenderer = createDeferredRenderer(() => leftPanelNode, paintQueueList);

export async function refreshQueueList(active) {
  if (!queueListNode || !currentWorkspace) return;
  if (active !== undefined) queueActive = active;
  queueListRenderer.run();
}

// The Queues of the selected Workspace live in the left panel, like the Chats. A Queue is added in Settings → Queues.
export function queuesSection(active) {
  queueListNode = h("div", { class: "nav-group-items", "data-testid": "nav-queues", role: "list" });
  refreshQueueList(active).catch(() => {});
  return navFoldGroup({ key: "queues", title: "Queues", icon: "queue", list: queueListNode, className: "nav-queues" });
}

// Agents opens a menu to its screens (a button, not a link): Agent Tools and Presets, and the two New forms.
function agentsMenuButton(current) {
  const items = () => {
    const hash = currentHash();
    const onTools = /^#\/agents\/tools(\/|$|\?)/.test(hash) && !/^#\/agents\/tools\/new(\/|$|\?)/.test(hash);
    const onPresets = /^#\/agents\/presets(\/|$|\?)/.test(hash) && !/^#\/agents\/presets\/new(\/|$|\?)/.test(hash);
    const base = [
      { text: "Agent Tools", href: agentsRoute("tools"), current: onTools },
      { text: "Presets", href: agentsRoute("presets"), current: onPresets },
    ];
    const actions = [
      can("admin", null) ? { text: "New Agent Tool", href: agentsRoute("tools", "new"), icon: "plus" } : null,
      can("user", null) ? { text: "New Preset", href: agentsRoute("presets", "new"), icon: "plus" } : null,
    ].filter(Boolean);
    if (actions.length) actions[0].dividerBefore = true;
    return [...base, ...actions];
  };
  return h("button", { type: "button", class: "nav-row", title: "Agents", "aria-label": "Agents", "aria-haspopup": "menu", "aria-expanded": "false", "aria-current": current ? "page" : null, "data-agents-menu": "",
    onclick: (e) => {
      e.stopPropagation();
      const btn = e.currentTarget;
      if (btn.getAttribute("aria-expanded") === "true") { closePopup(); return; }
      openFlyoutMenu(btn, items(), { label: "Agents" });
    } },
    icon("sparkles"), h("span", { class: "lbl" }, "Agents"), h("span", { class: "nav-flyout-arrow lbl", "aria-hidden": "true" }, icon("chevron")));
}

// The left panel: the Workspace switcher, then the screens of the selected Workspace (see docs/design/ui/overview.md).
export function leftPanel(active, left = null) {
  const brand = h("a", { class: "brand", href: "#/", "aria-label": "TowaFlow" }, brandLogo());
  const body = left ? h("div", { class: "panel-body", "data-testid": "left-panel-body" }, left) : h("div", { class: "panel-body", "data-testid": "left-panel-body" },
    can("viewer", null) ? navSection({ items: [
      leftLink(knowledgeRoute("knowledge"), "Knowledge", active === "knowledge", "knowledge"),
      leftLink(knowledgeRoute("notes"), "Notes", active === "notes", "note"),
      agentsMenuButton(active === "agents"),
    ] }) : null,
    currentWorkspace ? navSection({ items: [
      newChatLink(),
      leftLink(workspaceUrl("tasks"), "Tasks", active === "tasks", "tasks"),
      backgroundAutomation() ? queuesSection(active) : null,
      backgroundAutomation() ? leftLink(workspaceUrl("history"), "Run History", active === "history", "history") : null,
    ] }) : null,
    currentWorkspace ? navSection({ className: "nav-section--history", items: [pinnedSection(), chatsSection()] }) : null,
    currentWorkspace ? null : h("p", { class: "nav-note" }, "No workspace yet. Add one in Settings → Workspaces."));
  // The settings screen has no footer: its navigation has the Workspace picker, and Back leaves it.
  const footer = left ? null : h("footer", { class: "panel-foot left-foot" },
    h("div", { class: "left-bottom" }, h("button", { type: "button", class: "nav-row", "aria-haspopup": "menu", "aria-expanded": "false", onclick: (e) => { e.stopPropagation(); openSettingsMenu(e.currentTarget); } }, icon("settings"), h("span", { class: "lbl" }, "Settings"))));
  const panel = h("nav", { class: "panel left-panel", "data-testid": "left-panel", "aria-label": "Main" }, h("header", { class: "panel-header" }, panelToggle("left"), brand), body, ...(footer ? [footer] : []));
  panel.append(panelGrip("left", panel));
  openFoldedOnClick(panel);
  return panel;
}

export const SCREEN_LABEL = { home: "Home", "settings-workspace": "Settings", "settings-system": "Settings", knowledge: "Knowledge", notes: "Notes", agents: "Agents", chat: "Chats", chats: "Chats", tasks: "Tasks", history: "Run History" };

export function screenLabel(active) {
  if (active.startsWith("queue")) return "Queues";
  return SCREEN_LABEL[active] || "";
}

let crumbHost = null;
let shellNode = null;
let leftPanelNode = null;
let centerPanelNode = null;
let rightPanelNode = null;
let leftPanelKey = null;

// The breadcrumb: the Workspace, then the given parts, the last in bold. A part is text or an element (a Chat's title can be
// edited in place); `actions` goes at the right end of the line.
let crumbParts = [];
let crumbActions = null;
let crumbTail = [];  // the item whose details are open (TASK#3): the last part of the breadcrumb
function paintCrumb() {
  if (!crumbHost) return;
  const { element, workspace } = crumbHost;
  const all = [...crumbParts, ...crumbTail];
  const last = all.length - 1;
  element.replaceChildren(
    ...(workspace ? [h("span", { class: "crumb-workspace" }, workspace, " / ")] : []),
    ...all.map((part, i) => (i === last ? h("span", { class: "crumb-screen" }, part) : h("span", { class: "crumb-workspace" }, part, " / "))),
    ...(crumbActions ? [h("span", { class: "crumb-actions" }, crumbActions)] : []));
}
export function setCrumb(parts, actions = null) {
  crumbParts = parts;
  crumbActions = actions;
  paintCrumb();
  const labels = (parts || []).map((part) => (typeof part === "string" ? part : part?.textContent || "")).map((s) => s.trim()).filter(Boolean);
  document.title = labels.length ? `${labels.join(" · ")} — TowaFlow` : "TowaFlow";
}
setTailSink((nodes) => { crumbTail = nodes?.length ? [h("span", null, ...nodes)] : []; paintCrumb(); });

export function shell(active, { left = null } = {}) {
  if (active !== "chat") closeRightPanel();  // the Chat's panel starts closed, and a visit to another screen closes it again
  stopWatching();
  document.body.classList.remove("nav-open");
  applyPanels();
  const workspace = workspaces.find((p) => p.name === currentWorkspace);
  const crumb = h("div", { class: "crumb", "data-testid": "breadcrumb" });
  crumbHost = { element: crumb, workspace: workspace && active !== "knowledge" && active !== "notes" && active !== "settings-system" ? workspace.display_name || workspace.name : null };  // Knowledge, Notes and the System settings belong to no Workspace
  crumbTail = [];
  setCrumb([screenLabel(active)]);
  const view = h("div", { id: "view", class: "panel-body", "data-testid": "view" });
  const centerFoot = h("footer", { class: "panel-foot" });
  // Floating notifications appear under the bell at the top right of the center stage.
  let serverProblem = null;
  let feed = [];
  const popups = h("div", { class: "popup-notes", "data-testid": "popup-notices", "aria-label": "Notices", "aria-live": "polite", hidden: true });
  setPopupsSuspended(false);
  setPopupHost(popups);
  function paintWarnings() {
    setServerPopup(serverProblem);
    setStatePopups(popupNotices(feed, currentWorkspace, currentHash()));
  }
  const bell = notificationBell({
    onChange: (items) => { feed = items; paintWarnings(); },
    onToggle: setPopupsSuspended,
  });
  const stage = h("div", { class: "center-stage" }, view, popups);
  const center = h("main", { class: "panel center-panel", "data-testid": "center-panel" }, h("header", { class: "panel-header" },
    h("button", { type: "button", class: "menubtn", "aria-label": "Menu", onclick: () => document.body.classList.toggle("nav-open") }, "☰"), crumb, bell.element, panelToggle("right")), stage, centerFoot);
  const panelKey = `${currentWorkspace || ""}:${left ? active : "default"}:${backgroundAutomation()}`;  // Background automation toggles extra navigation
  if (!shellNode?.isConnected) {
    shellNode = h("div", { class: "shell", "data-testid": "app-shell" });
    leftPanelNode = null;
    centerPanelNode = null;
    rightPanelNode = null;
    leftPanelKey = null;
  }
  const panelChanged = leftPanelKey !== panelKey || !leftPanelNode?.isConnected;
  if (panelChanged) {
    const nextLeft = leftPanel(active, left);
    if (leftPanelNode?.isConnected) leftPanelNode.replaceWith(nextLeft);
    else shellNode.prepend(nextLeft);
    leftPanelNode = nextLeft;
    leftPanelKey = panelKey;
  } else {
    updateLeftPanelCurrent();
  }
  const right = createRightPanel();
  if (centerPanelNode?.isConnected) centerPanelNode.replaceWith(center);
  else shellNode.append(center);
  centerPanelNode = center;
  if (rightPanelNode?.isConnected) rightPanelNode.replaceWith(right);
  else shellNode.append(right);
  rightPanelNode = right;
  if (!shellNode.isConnected) app.replaceChildren(shellNode);
  // The Workspace sidebar is a persistent part of the shell. Route changes replace the center and details panels,
  // not the left panel or its lists; this keeps their DOM, fold state and scroll position in place.
  updateLeftPanelCurrent();
  // Workspaces and the current Workspace's Queues are read again whenever they change: the sidebar lists them.
  async function refreshWorkspaces() {
    const latest = await apiItems("/workspaces");
    setWorkspaces(latest);
    const workspace = latest.find((item) => item.name === currentWorkspace) || latest[0];
    if (!workspace || workspace.name !== currentWorkspace) return;
    try { setWorkspaceQueues((await api("GET", listPath(workspace.name, "queues"))).items); refreshQueueList().catch(() => {}); } catch (_) { /* this credential may not have queue access */ }
  }
  // The server is reported only when something is wrong: the notification stream has been down for a while.
  const stopListening = onConnection((up) => {
    serverProblem = up ? null : "The server cannot be reached.";
    paintWarnings();
  });
  registerStopper(stopListening);
  if (panelChanged) refreshWorkspaces().catch(() => {});
  bell.start();
  registerStopper(bell.close);
  if (panelChanged && !left) refreshChatList().catch(() => {});
  // Background automation being switched (here or elsewhere) draws the screen again, so it shows what is enabled.
  watch({ workspace: null, areas: ["client_preferences"] }, async () => { if (await loadPreferences()) window.dispatchEvent(new HashChangeEvent("hashchange")); });
  if (currentWorkspace) {
    watch({ workspace: "*", areas: ["workspaces", "queues"] }, refreshWorkspaces);
    watch({ workspace: currentWorkspace, areas: ["chats"] }, refreshChatList);
    watch({ workspace: currentWorkspace, areas: ["queues"] }, () => refreshQueueList().catch(() => {}));
  } else {
    watch({ workspace: "*", areas: ["workspaces"] }, refreshWorkspaces);
  }
  return view;
}

function updateLeftPanelCurrent() {
  if (!leftPanelNode) return;
  const current = currentHash();
  for (const link of leftPanelNode.querySelectorAll("a[href]")) {
    const href = link.getAttribute("href");
    // a link may name one more address it stands for (Messages in Settings is also the System text page)
    if (href && href.startsWith("#/") && (href === current || link.dataset.alsoCurrent === current)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const agents = leftPanelNode.querySelector("[data-agents-menu]");
  if (agents) { if (/^#\/agents(\/|\?|$)/.test(current)) agents.setAttribute("aria-current", "page"); else agents.removeAttribute("aria-current"); }
}
