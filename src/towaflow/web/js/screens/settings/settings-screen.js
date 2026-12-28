import { isAbort, registerStopper } from "../../core/api.js";
import { currentHash, isSettingsHash, navigate, parseHash, replaceRoute, subRoute, systemSettingsRoute, workspaceRoute } from "../../core/router.js";
import { watch, watchNow } from "../../core/events.js";
import { closePopup, h, hasOpenModalOrPopup, openFlyoutMenu } from "../../ui/dom.js";
import { hideRight } from "../../shell/right-panel.js";
import { workspaceTabs, workspaceSettingsContent } from "./settings-workspace.js";
import { settingsPagesFor, systemSettingsContent } from "./settings-system.js";
import { currentWorkspace, workspaces, workspaceUrl, rememberWorkspace } from "../../core/state.js";
import { navItem, navLink, navPicker, navSection, navSubgroup } from "../../shell/nav.js";
import { setCrumb, shell } from "../../shell/shell.js";
import { signOut } from "../sign-in.js";

// The settings screen: Workspace settings (the selected Workspace) and System settings (all of TowaFlow). It is a screen
// of the shell like the Workspace screens, with an address of its own: #/w/<name>/settings/<page> and #/settings/<page>.
// The navigation is the body of the left panel; the page chosen is drawn in the center, and the System pages that list items
// show one beside the list in the right panel. Esc and Back return to the screen the person came from.
let cameFrom = null;  // the address of the screen before the settings

const isSettingsAddress = isSettingsHash;

const settingsUrl = (group, page, workspace = currentWorkspace, itemId = null) => (
  group === "workspace"
    ? subRoute(workspaceRoute(workspace, "settings", page), itemId)
    : systemSettingsRoute(page, itemId)
);

// Goes to a settings address, remembering where the person was.
function goTo(url) {
  const hash = currentHash();
  if (!isSettingsAddress(hash)) cameFrom = hash;
  navigate(url);
}

function goBack() {
  navigate(cameFrom && !isSettingsAddress(cameFrom) ? cameFrom : currentWorkspace ? workspaceUrl("chat") : "#/");
  cameFrom = null;
}

// The groups of pages this person can open now: the selected Workspace's pages, then the System pages their credential allows.
function groupsNow() {
  const groups = [];
  const workspace = workspaces.find((p) => p.name === currentWorkspace);
  if (workspace) groups.push({ key: "workspace", label: "Workspace", sub: workspace.display_name || workspace.name, pages: workspaceTabs() });
  const system = settingsPagesFor();
  if (system.length) groups.push({ key: "system", label: "System", sub: "", pages: system });
  return groups;
}

// The icon of each page, so the navigation reads like the Workspace screens' and stays usable when the panel is folded.
const PAGE_ICONS = {
  general: "sliders", runtime: "settings",
  workspaces: "workspaces", "container-profiles": "container", workflows: "workflow", queues: "queue",
  instructions: "edit",
  archive: "archive",
  permissions: "shield", tokens: "key", audit: "history",
};
const LABELS = {
  general: "General", runtime: "Runtime",
  workspaces: "Workspaces", "container-profiles": "Container Profiles", workflows: "Workflows", queues: "Queues",
  instructions: "Instructions (AGENTS.md)",
  archive: "Archive",
  permissions: "Permissions", tokens: "Personal access tokens", audit: "Security log",
};

// Another Workspace is chosen from the head of the Workspace group. A Workspace page stays on the same page of the
// other Workspace; a System page has no Workspace in its address, so the screen is drawn again for the new one.
function pickWorkspace(anchor, page, scope) {
  if (anchor.getAttribute("aria-expanded") === "true") { closePopup(); return; }
  openFlyoutMenu(anchor, workspaces.map((workspace) => ({
    text: workspace.display_name || workspace.name, current: workspace.name === currentWorkspace,
    meta: workspace.name === currentWorkspace ? "Current" : "",
    onclick: () => {
      if (workspace.name === currentWorkspace) return;
      rememberWorkspace(workspace.name);
      if (scope === "workspace") navigate(settingsUrl("workspace", page, workspace.name));
      else window.dispatchEvent(new HashChangeEvent("hashchange"));
    },
  })), { label: "Workspace" });
}

// The body of the left panel on a settings screen: the Current workspace picker with the pages of that Workspace, then
// the App / Data / Security sections. Without a Workspace the first part is left out.
function navigation(groups, shownPage, shownScope) {
  const wsGroup = groups.find((g) => g.key === "workspace");
  const sysPages = settingsPagesFor();

  const item = (itemScope, key) => navItem({
    href: settingsUrl(itemScope, key),
    text: LABELS[key],
    current: itemScope === shownScope && key === shownPage,
    icon: PAGE_ICONS[key] || "settings",
    flat: true,
  });
  const systemItems = (keys) => keys.filter((key) => sysPages.some(([k]) => k === key)).map((key) => item("system", key));
  const section = (title, className, ...subgroups) => {
    const filled = subgroups.filter((items) => items.length);
    return filled.length ? navSection({ title, className, items: filled.map((items) => navSubgroup(items)) }) : null;
  };

  const picker = wsGroup ? navPicker({
    title: "Current workspace",
    label: wsGroup.sub || "Workspace",
    icon: "workspace",
    ariaLabel: "Choose the Workspace",
    className: "nav-workspace-picker nav-settings-section",
    items: [navSubgroup(wsGroup.pages.map(([key]) => item("workspace", key)))],
    onPick: (anchor) => pickWorkspace(anchor, shownPage, shownScope),
  }) : null;

  return h("div", { class: "settings-nav", role: "navigation", "aria-label": "Settings sections" },
    navLink(cameFrom && !isSettingsAddress(cameFrom) ? cameFrom : currentWorkspace ? workspaceUrl("chat") : "#/", "Back", false, "back", "nav-settings-back"),
    picker,
    section("App", "nav-settings-section", systemItems(["general", "runtime", "workspaces", "container-profiles"])),
    section("Data", "nav-settings-section", systemItems(["archive"])),
    section("Security", "nav-settings-section", systemItems(["tokens", "audit"])));
}

// Whether `page` can be shown for `scope` now.
const opens = (scope, page) => scope === "system"
  ? settingsPagesFor().some(([key]) => key === page)
  : groupsNow().some((g) => g.key === "workspace" && g.pages.some(([key]) => key === page));

// The settings screen showing `page` of `scope` ("workspace" or "system"). A page that does not exist, or that this
// credential may not open, is replaced by the first page it may open.
export async function settingsView(scope, page, itemId = null) {
  const groups = groupsNow();
  if (!opens(scope, page)) {
    const sys = groups.find((g) => g.key === "system");
    const ws = groups.find((g) => g.key === "workspace");
    const fallback = sys?.pages[0] ? ["system", sys.pages[0][0]] : ws?.pages[0] ? ["workspace", ws.pages[0][0]] : null;
    replaceRoute(fallback ? settingsUrl(fallback[0], fallback[1]) : currentWorkspace ? workspaceUrl("chat") : "#/");
    return;
  }
  const label = LABELS[page];
  const stops = [];
  const view = shell(`settings-${scope}`, { left: navigation(groups, page, scope) });
  view.classList.add("settings-view");
  const body = view;  // the screen body is the shell's view, like a modal's panel-body
  setCrumb(["Settings", label]);
  let shown = page;
  const onKey = (e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (hasOpenModalOrPopup()) return;  // a menu or a dialog on top has it
    if (itemId !== null) {
      const backBtn = /** @type {HTMLElement | null} */ (body.querySelector(".back-btn"));
      if (backBtn) { backBtn.click(); return; }
      navigate(settingsUrl(scope, page));
      return;
    }
    goBack();
  };
  document.addEventListener("keydown", onKey);
  registerStopper(() => { document.removeEventListener("keydown", onKey); stops.splice(0).forEach((stop) => stop()); });
  const host = {
    body, center: body, pane: undefined,  // the pane is the shell's right panel
    setCrumb: (parts) => setCrumb(["Settings", ...parts]),
    alive: (p) => body.isConnected && shown === p,
    watch: (spec, refresh) => { const stop = watch(spec, refresh); stops.push(stop); return stop; },
    watchNow: (spec, refresh) => { const stop = watchNow(spec, refresh); stops.push(stop); return stop; },
    // Another page is another address; the page being shown is drawn again in place (after a save, say).
    go: async (target) => {
      const other = scope === "system" ? "workspace" : "system";
      const owner = opens(scope, target) ? scope : opens(other, target) ? other : null;
      if (!owner) return;
      const url = settingsUrl(owner, target);
      if (currentHash() !== url) { navigate(url); return; }
      await draw(target, null);
    },
  };
  async function draw(target, targetItemId) {
    stops.splice(0).forEach((stop) => stop());
    shown = target;
    body.replaceChildren();
    hideRight();  // all settings pages render in the center
    try { await (scope === "workspace" ? workspaceSettingsContent : systemSettingsContent)(host, target, targetItemId); } catch (error) { if (!isAbort(error)) throw error; }  // the page was left while it loaded
  }
  await draw(page, itemId);
}

export function openWorkspaceSettings(tab = "instructions") {
  if (!currentWorkspace || !workspaces.some((p) => p.name === currentWorkspace)) return;
  const tabs = workspaceTabs();
  const target = tabs.some(([key]) => key === tab) ? tab : tabs[0]?.[0];
  if (target) goTo(settingsUrl("workspace", target));
}

// The settings of another Workspace: the address names it, and the screen switches to it.
export function openWorkspaceSettingsFor(workspace, tab, itemId = null) {
  if (!workspaces.some((p) => p.name === workspace)) return;
  const tabs = workspaceTabs();
  const target = tabs.some(([key]) => key === tab) ? tab : tabs[0]?.[0];
  if (target) goTo(settingsUrl("workspace", target, workspace, target === tab ? itemId : null));
}

export function openSystemSettings(page = null, itemId = null) {
  const pages = settingsPagesFor();
  if (!pages.length) return;
  const matched = page && pages.some(([key]) => key === page);
  goTo(settingsUrl("system", matched ? page : pages[0][0], currentWorkspace, matched ? itemId : null));
}

// The Settings menu puts the three person-facing actions at the top level.
export function settingsMenu(anchor) {
  if (anchor.getAttribute("aria-expanded") === "true") { closePopup(); return; }
  const workspaceItems = workspaces.map((workspace) => ({
    text: workspace.display_name || workspace.name, current: workspace.name === currentWorkspace,
    meta: workspace.name === currentWorkspace ? "Current" : "",
    onclick: () => {
      if (workspace.name === currentWorkspace) return;
      const { parts } = parseHash();
      const area = parts[2] || "chat";
      rememberWorkspace(workspace.name);
      navigate(workspaceUrl(["chat", "tasks", "history"].includes(area) ? area : "chat"));
    },
  }));
  const sysPages = settingsPagesFor();
  const wsTabs = currentWorkspace ? workspaceTabs() : [];
  const settingsHref = sysPages.length
    ? settingsUrl("system", sysPages.some(([k]) => k === "general") ? "general" : sysPages[0][0])
    : (currentWorkspace && wsTabs.length ? settingsUrl("workspace", wsTabs[0][0]) : null);
  const openSettings = () => {
    if (sysPages.length) openSystemSettings("general");
    else openWorkspaceSettings();
  };
  openFlyoutMenu(anchor, [
    { text: "Workspace", icon: "workspace", children: workspaceItems.length ? workspaceItems : [{ text: "No workspaces available", disabled: true }] },
    { text: "Settings", icon: "settings", href: settingsHref, disabled: !settingsHref, onclick: openSettings },
    { text: "Sign out", icon: "logout", danger: true, dividerBefore: true, onclick: signOut },
  ], { label: "Settings", className: null });
}

