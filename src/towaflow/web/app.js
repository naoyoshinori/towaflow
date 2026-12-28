// TowaFlow web interface. No framework, nothing loaded from other sites.
// Every piece of text from the server (titles, Task content, logs, planner replies) is inserted as a text
// node, never as HTML: see docs/design/web-security.md, threat 5.

import { api, isAbort, newScreen, setAttemptErrorHandler, setUnauthorizedHandler } from "./js/core/api.js";
import { navigate, parseHash, parseJobDetailRoute, replaceRoute, trySwitchActiveTab } from "./js/core/router.js";
import { app, h, toast } from "./js/ui/dom.js";
import { openSystemSettings, openWorkspaceSettingsFor, settingsMenu, settingsView } from "./js/screens/settings/settings-screen.js";
import { loginPage, startSession, takeFragmentToken } from "./js/screens/sign-in.js";
import { setShellActions } from "./js/shell/actions.js";
import { backgroundAutomation, currentWorkspace, ensureBootstrap, listPath, me, workspaceUrl, workspaces, rememberWorkspace, setCurrentWorkspace, setMe, setWorkspaceQueues, setWorkspaces } from "./js/core/state.js";

// ---------------------------------------------------------------- composition root wiring

setAttemptErrorHandler((message) => toast(message, true));
setUnauthorizedHandler(() => {
  const wasIn = !!me;
  setWorkspaces([]);
  setCurrentWorkspace(null);
  setWorkspaceQueues([]);
  loginPage(wasIn ? "Your session has ended. Sign in again." : undefined);
});
setShellActions({
  openSettingsMenu: settingsMenu,
  openWorkspaceSettingsFor,
  openSystemSettings,
  clearChatDraft: (workspace, sessionId) => { import("./js/screens/chat/chat-drafts.js").then((m) => m.clearChatDraft(workspace, sessionId)); },
});

// ---------------------------------------------------------------- routing

let routeSeq = 0;

/**
 * Dynamically load a screen module and invoke its view function only if this route is still active.
 * @param {number} seq
 * @param {() => Promise<any>} loader
 * @param {(mod: any) => Promise<unknown>} invoke
 */
async function openScreen(seq, loader, invoke) {
  const mod = await loader();
  if (seq !== routeSeq) return;
  await invoke(mod);
}

async function route() {
  const { parts: initialParts } = parseHash();
  const fastJobRoute = me && currentWorkspace && initialParts[0] === "w" && initialParts[1] === currentWorkspace
    ? parseJobDetailRoute(initialParts)
    : null;
  if (fastJobRoute && !fastJobRoute.needsNormalize && backgroundAutomation() && trySwitchActiveTab(fastJobRoute.key, fastJobRoute.tab)) {
    return;  // same workspace, source, queue, and job: switch tab in place without tearing down the screen
  }

  const seq = ++routeSeq;  // a later route() makes this one stale: it must draw nothing and touch no shared state
  newScreen();  // the Reads of the screen being left are aborted
  const token = takeFragmentToken();
  if (token !== null) {
    try { await startSession(token); } catch (error) { loginPage(error.message); return; }
    if (seq !== routeSeq) return;
    setMe(null);
  }
  try {
    if (!me) setMe(await api("GET", "/me"));
    await ensureBootstrap();
  } catch (error) {
    if (isAbort(error) || seq !== routeSeq) return;
    if (error.status !== 401) app.replaceChildren(h("div", { class: "gate" }, h("h1", null, "TowaFlow"), h("p", { class: "note bad", role: "alert" }, error.message)));
    return;  // a 401 has shown the sign-in page
  }
  if (seq !== routeSeq) return;
  const { parts, query: hashQuery } = parseHash();
  let view;
  if (parts[0] === "knowledge") {
    view = openScreen(seq, () => import("./js/screens/knowledge/knowledge.js"), (m) => m.knowledgeView(hashQuery.get("type") === "note" ? "notes" : "knowledge"));
  } else if (parts[0] === "agents") {
    view = openScreen(seq, () => import("./js/screens/agents/agents.js"), (m) => m.agentsView(parts[1], parts[2]));
  } else if (parts[0] === "settings") {
    view = settingsView("system", parts[1], parts[2] || null);
  } else if (parts[0] === "w" && parts[1] && workspaces.some((p) => p.name === parts[1])) {
    if (parts[1] !== currentWorkspace) {  // the address names another workspace: its queues go in the sidebar
      rememberWorkspace(parts[1]);
      let queues;
      try { queues = (await api("GET", listPath(currentWorkspace, "queues"))).items; } catch (error) { queues = isAbort(error) ? null : []; }
      if (seq !== routeSeq || queues === null) return;  // another address was opened while the queues were read
      setWorkspaceQueues(queues);
    }
    rememberWorkspace(parts[1]);
    const jobRoute = parseJobDetailRoute(parts);
    if (jobRoute) {
      if (!backgroundAutomation()) { navigate(workspaceUrl("tasks")); return; }
      if (jobRoute.needsNormalize) { replaceRoute(jobRoute.canonicalHash); return; }
      view = openScreen(seq, () => import("./js/screens/queue/job-detail.js"), (m) => m.jobDetailView(jobRoute));
    } else {
      const [, , area = "chat", id, subId] = parts;
      if (!backgroundAutomation() && (area === "history" || area === "queue")) { navigate(workspaceUrl("tasks")); return; }  // Queues and Run History require Background automation
      if (area === "chat") view = openScreen(seq, () => import("./js/screens/chat/chat.js"), (m) => m.chatView(id || null));
      else if (area === "chats") view = openScreen(seq, () => import("./js/screens/chat/chats.js"), (m) => m.chatsView());
      else if (area === "history") view = openScreen(seq, () => import("./js/screens/queue/history.js"), (m) => m.historyView());
      else if (area === "queue") view = openScreen(seq, () => import("./js/screens/queue/queue.js"), (m) => m.queueView(id));
      else if (area === "tasks") view = openScreen(seq, () => import("./js/screens/tasks/tasks.js"), (m) => m.tasksView(id || null));
      else if (area === "settings") view = settingsView("workspace", id, subId || null);
      else { navigate(workspaceUrl("chat")); return; }
    }
  } else {
    if (currentWorkspace) { navigate(workspaceUrl("chat")); return; }  // old links (settings included), an unknown Workspace and the bare address
    view = openScreen(seq, () => import("./js/screens/home.js"), (m) => m.homeView());
  }
  view.catch((error) => {
    if (error.status === 401 || isAbort(error) || seq !== routeSeq) return;  // api() has shown the sign-in page
    toast(error.message, true);
  });
}
window.addEventListener("hashchange", route);
route();
