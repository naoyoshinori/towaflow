import { api, attempt, registerStopper } from "../../core/api.js";
import {
  cancelChat, createChat, deleteChat, getChat,
  postChatMessage, updateChat, updateTask,
} from "../../core/api-client.js";
import { createSingleFlight } from "../../core/async.js";
import { replaceRoute, workspaceRoute } from "../../core/router.js";
import { loadPresets } from "../../core/presets.js";
import { loadAgents } from "../settings/settings-definitions.js";
import { watchNow } from "../../core/events.js";
import { editableTitle, h, hasOpenOverlay, icon, iconButton, isEditingInlineTitle, toast } from "../../ui/dom.js";
import { label } from "../../core/common.js";
import { openKnowledgeModal } from "../knowledge/knowledge-modal.js";
import { setCollapsed } from "../../shell/panel-controls.js";
import { showTemp } from "../../shell/notices.js";
import {
  agentConfigNames, buildTemplates, createChatComposer, fetchInstructionItems,
  messageBody,
} from "./chat-composer.js";
import { resolveNewChatInitialState } from "./chat-composer-logic.js";
import { createChatAgentControls, resolveToolConfigState } from "./chat-controls.js";
import {
  clearChatDraft, normalizeInstructionRows, pruneChatDrafts,
  readChatDraft, readNewChatPrefs, writeChatDraft, writeNewChatPrefs,
} from "./chat-drafts.js";
import { assistantActions, createChatStage, messageBubble, runningIndicator } from "./conversation.js";
import { createConversation } from "./conversation-feed.js";
import { bindComposer } from "./permissions.js";
import { setRight } from "../../shell/right-panel.js";
import { chatTaskMenu, loadWorkspaceQueues } from "../tasks/task-menu.js";
import { openTaskModal } from "../tasks/task-modal.js";
import { setCrumb, shell } from "../../shell/shell.js";
import { can, consumeChatDraft, currentWorkspace, inWorkspace, workspacePath, workspaceUrl } from "../../core/state.js";

// The New Chat screen: nothing is created until the person sends the first message.
async function newChatView() {
  const view = shell("chat");
  setCrumb(["New Chat"]);
  if (!can("user")) {  // a read-only credential can look at Chats but starts none
    view.replaceChildren(h("div", { class: "newchat" }, h("h2", null, "New Chat"), h("p", { class: "muted" }, "This credential can read this Workspace but cannot start a Chat.")));
    return;
  }
  pruneChatDrafts();
  const draft = consumeChatDraft();
  const [agents, presets, knowledgeRes] = await Promise.all([
    loadAgents().catch(() => null),
    loadPresets(),
    fetchInstructionItems(),
  ]);
  const templates = buildTemplates(presets, knowledgeRes);
  const saved = !draft ? readNewChatPrefs(currentWorkspace) : null;

  let { agent, agentConfigName, initialRows, initialPresetId, initialText } = resolveNewChatInitialState({
    draft,
    saved,
    agents,
    presets,
    templates,
  });

  const syncConfigForAgent = (preferred = null) => {
    const names = agentConfigNames(agents?.find((a) => a.name === agent) || null);
    agentConfigName = names.length ? (preferred && names.includes(preferred) ? preferred : names[0]) : "";
  };

  let controls = null;
  const composer = createChatComposer({
    placeholder: "Describe what you want done.",
    autofocus: true,
    onSend: () => submit(),
    menus: {
      toolConfig: () => controls.toolConfigMenu(),
      preset: () => controls.presetMenu(),
    },
  });
  const { input } = composer;

  const savePrefs = ({ text = input.value, instructions = controls?.getRows() ?? initialRows } = {}) => writeNewChatPrefs(currentWorkspace, {
    text,
    presetId: controls ? controls.getPresetId() : initialPresetId,
    agentToolName: agent,
    agentConfigName,
    instructions,
  });

  controls = createChatAgentControls({
    composer,
    getAgents: () => agents,
    getPresets: () => presets,
    getTemplates: () => templates,
    getToolState: () => resolveToolConfigState({ agents, toolName: agent, configName: agentConfigName }),
    allowToolChange: () => true,
    allowPreset: () => true,
    initialRows,
    initialPresetId,
    onSelectTool: (tool, config) => {
      agent = tool;
      agentConfigName = config;
      savePrefs();
      controls.paint();
    },
    onApplyPresetTool: (preset) => {
      if (!preset.agent_tool) agent = "";
      else if (preset.agent_tool.status === "ok") agent = preset.agent_tool.name;
      syncConfigForAgent(preset.agent_config_name || null);
      savePrefs();
      controls.paint(true);
    },
    onPersist: () => savePrefs(),
  });

  composer.setControlState({
    attach: { visible: true, disabled: false },
    preset: { visible: true, disabled: false },
    toolConfig: { visible: true, disabled: !agents },
  });
  input.addEventListener("input", () => savePrefs());
  controls.paint();

  const sendLock = createSingleFlight((busy) => composer.setSendLocked(busy));
  async function submit() {
    const text = input.value.trim();
    const ws = currentWorkspace;
    if (!text || !ws || sendLock.busy) return;
    await sendLock.run(async () => {
      const isAcp = (agents?.find((a) => a.name === agent) || null)?.type === "acp";
      /** @type {import("../../core/api-client.js").ChatCreate} */
      const chatBody = { agent_tool_name: agent || null };
      if (isAcp && agentConfigName) chatBody.agent_config_name = agentConfigName;
      const chat = await attempt(() => createChat(ws, chatBody));
      if (!chat) return;
      const body = await messageBody(text, controls.getRows());
      const message = await attempt(() => postChatMessage(ws, chat.number, body));
      if (!message) {  // the Agent cannot run: no empty Chat is left behind, and the text stays in the box
        await attempt(() => deleteChat(ws, chat.number));
        return;
      }
      savePrefs({ text: "", instructions: [] });
      replaceRoute(workspaceRoute(ws, "chat", chat.number));
    });
  }
  view.replaceChildren(h("div", { class: "newchat" }, h("h2", null, "What do you want to work on?"), composer.element));
  if (initialText) { input.value = initialText; composer.resize(); }
  input.focus();
}

// Shared interactive conversation stage used by both Chat (`chatView`) and Job Chat (`jobChatView`).
export function mountConversation({
  view,
  path,
  bubble,
  turnActions,
  beforeRead,
  watch,
  menus = {},
  mayWork,
  isStopActive,
  canSubmit = () => true,
  composerBase,
  sendMessage,
  cancelRun,
  getInstructionRows,
  onMeta = null,
  onMessage = null,
  onCreated = null,
  onEnd = null,
  onDecided = null,
  onInput = null,
  onAfterSend = null,
  onAfterCancel = null,
  paintControls = null,
}) {
  const stage = createChatStage();
  const { scroller, scrollBottom } = stage;
  registerStopper(stage.destroy);
  view.replaceChildren(h("section", { class: "chat-main", "aria-label": "Conversation" }, stage.element));

  const indicator = runningIndicator();
  const conv = createConversation({
    path, scroller, indicator,
    bubble,
    turnActions,
    beforeRead,
    onMessage,
    onChange: (found) => {
      onMeta?.(found, conv);
      updateControls();
      requestAnimationFrame(() => scrollBottom.update());
    },
    onPending: () => updateControls(),
    onDecided,
    onCreated,
    onEnd,
  });
  const permissions = conv.permissions;
  scroller.append(conv.thread, conv.live.element, permissions.element, indicator.element);

  let stopping = false;
  const stop = iconButton("stop", "Stop", () => stopRun(), { class: "composer-stop hidden" });
  const chatBox = createChatComposer({
    placeholder: "Describe what you want done.",
    tools: [stop],
    onSend: () => primaryAction(),
    onSubmit: () => { if (!isStopActive(conv) || permissions.question()) submit(); },
    menus,
  });
  const { input, send, resize: resizeInput } = chatBox;
  stage.setDock(permissions.popup, chatBox.element);

  const paintStatus = () => {
    // While a Question takes the primary button for answering, show Stop beside it so the turn can still be cancelled.
    stop.classList.toggle("hidden", !mayWork || !isStopActive(conv) || !permissions.question());
    stop.disabled = stopping;
  };
  let updating = false;
  const updateControls = () => {
    if (updating) return;
    updating = true;
    try {
      composer?.update();
      paintControls?.(chatBox, permissions, input);
      paintStatus();
    } finally {
      updating = false;
    }
  };
  const sendLock = createSingleFlight(() => updateControls());
  const composer = bindComposer(permissions, {
    input, send,
    base: () => composerBase({ conv, stopping, sendLock, input }),
    onUpdate: () => {
      if (updating) return;
      paintControls?.(chatBox, permissions, input);
      paintStatus();
    },
  });
  input.addEventListener("input", () => {
    if (!permissions.question() && !isStopActive(conv)) composer.update();
    if (!permissions.question()) onInput?.();
  });

  async function stopRun() {
    if (stopping) return;
    stopping = true;
    updateControls();
    try {
      const updated = await attempt(() => cancelRun());
      if (updated) onAfterCancel?.(updated);
    } finally {
      stopping = false;
      updateControls();
    }
  }

  async function primaryAction() {
    if (permissions.question()) { submit(); return; }
    if (isStopActive(conv)) { await stopRun(); return; }
    await submit();
  }

  async function submit() {
    if (composer.handle()) return;  // a question is shown: the box answers it
    const text = input.value.trim();
    if (!text || sendLock.busy || conv.waiting || conv.pending > 0 || !mayWork || !canSubmit()) return;
    await sendLock.run(async () => {
      const body = await messageBody(text, getInstructionRows());
      const message = await attempt(() => sendMessage(body));
      if (message) {
        input.value = "";
        resizeInput();
        onAfterSend?.(chatBox, permissions, input);
        conv.sent(message, { hasInstructions: Boolean(body.instructions?.length) });
      }
    });
  }

  const startWatch = () => watchNow(watch, () => conv.reload());
  return { stage, conv, permissions, chatBox, input, resizeInput, updateControls, paintStatus, startWatch };
}

export async function chatView(sessionId) {
  if (!sessionId) return newChatView();
  pruneChatDrafts();
  const view = shell("chat");
  const base = workspacePath(currentWorkspace);
  const chatPath = (rest) => inWorkspace(currentWorkspace, "chats", sessionId, rest);
  const tasksBody = h("div", { class: "task-list" });
  setRight({ ariaLabel: "Tasks", title: "Tasks", body: [tasksBody], fixed: true });

  // Tasks panel: pinned Tasks first, then the most recently updated (the server orders it). A row is the
  // pin button, the number, the status, the title and the menu (shown on hover or focus).
  const refreshTasks = async () => {
    const [tasksResp, queues] = await Promise.all([
      api("GET", `${base}/tasks?page_size=50`),
      loadWorkspaceQueues(currentWorkspace),
    ]);
    const tasks = tasksResp.items;
    const pinned = tasks.filter((t) => t.pinned_at);
    const recent = tasks.filter((t) => !t.pinned_at);
    const togglePin = async (t, e) => {
      e.stopPropagation();
      e.preventDefault();
      if (await attempt(() => updateTask(t, { pinned: !t.pinned_at }))) refreshTasks();
    };
    const row = (t) => {
      const isPinned = !!t.pinned_at;
      const pinBtn = h("button", {
        type: "button",
        class: "iconbtn small pin-toggle" + (isPinned ? " pin-on" : ""),
        title: isPinned ? "Unpin" : "Pin",
        "aria-label": isPinned ? "Unpin" : "Pin",
        "aria-pressed": String(isPinned),
        onclick: (e) => togglePin(t, e),
      }, icon("pin"));
      return h("div", { class: "task-row" },
        pinBtn,
        // A click opens the Task in a modal; the link still leads to the Tasks screen for a new tab.
        h("a", { class: "task-link", href: workspaceUrl("tasks", t.number), title: `#${t.number} ${t.title}`,
          onclick: (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return; e.preventDefault(); openTaskModal(t, { onChanged: refreshTasks }); } },
          h("span", { class: `dot s-${t.status}`, title: label(t.status), role: "img", "aria-label": label(t.status) }),
          h("span", { class: "n" }, `#${t.number}`),
          h("span", { class: "t" }, t.title)),
        chatTaskMenu(t, refreshTasks, { onEdit: () => openTaskModal(t, { onChanged: refreshTasks, edit: true }), queues }));
    };
    tasksBody.replaceChildren(
      h("h3", null, "Pinned"),
      ...(pinned.length ? pinned.map(row) : [h("div", { class: "empty" }, "No pinned tasks.")]),
      h("h3", { class: "spaced" }, "Recent"),
      ...(recent.length ? recent.map(row) : [h("div", { class: "empty" }, "No recent tasks.")]),
    );
  };
  watchNow({ workspace: currentWorkspace, areas: ["tasks", "jobs", "queues"] }, refreshTasks);

  // What the Agent registers with its MCP tools shows itself once: a Task opens the Tasks panel, the first Knowledge of
  // a turn opens its detail, any later one (or one while a dialog is open) is a notice with an Open button. The events
  // of a turn are replayed on a reload or a reconnect, so what was shown is remembered for this Chat in this tab.
  const shownKey = `towaflow:created:${currentWorkspace}:${sessionId}`;
  const shown = (() => { try { return new Set(JSON.parse(sessionStorage.getItem(shownKey) || "[]")); } catch (_) { return new Set(); } })();
  const remember = (key) => { shown.add(key); try { sessionStorage.setItem(shownKey, JSON.stringify([...shown].slice(-200))); } catch (_) { /* no storage: shown again at worst */ } };
  let openedKnowledge = false;  // the first one of this screen's turn opens by itself
  const agentCreated = (type, data) => {
    if (type === "agent.task.created") {
      const key = `task:${data.task_number}`;
      if (shown.has(key)) return;
      remember(key);
      setCollapsed("right", false);
      refreshTasks();
      return;
    }
    if (type === "agent.task.updated") {
      refreshTasks();
      return;
    }
    if (type === "agent.knowledge.updated") {
      const open = can("viewer", null) ? () => { openKnowledgeModal({ id: data.knowledge_id }).catch(() => toast("Could not open the Knowledge.", true)); } : null;
      showTemp({ key: `updated:knowledge:${data.knowledge_id}`, kind: "ok", text: `Knowledge #${data.knowledge_id} "${data.title}" updated`, ...(open ? { onOpen: open, linkText: "Open" } : {}) }, 15000);
      return;
    }
    const key = `knowledge:${data.knowledge_id}`;
    if (shown.has(key)) return;
    remember(key);
    const open = can("viewer", null) ? () => { openKnowledgeModal({ id: data.knowledge_id }).catch(() => toast("Could not open the Knowledge.", true)); } : null;
    if (open && !openedKnowledge && !hasOpenOverlay()) { openedKnowledge = true; open(); return; }
    showTemp({ key: `created:${key}`, kind: "ok", text: `Knowledge #${data.knowledge_id} "${data.title}" created`, ...(open ? { onOpen: open, linkText: "Open" } : {}) }, 15000);
  };

  const mayWork = can("user");
  /** @type {import("../../../../../../docs/generated/api-v1.d.ts").ChatResponse | null} */
  let chat = null;
  const savedDraft = readChatDraft(currentWorkspace, sessionId);
  let agents = null;
  let presets = [];
  let templates = [];
  let hasMessages = false;
  let loaded = false;  // the Agent can be changed only after we know the chat has no message yet
  let controls = null;

  const titleView = () => {
    const title = chat?.title || `CHAT#${sessionId}`;
    if (!mayWork) return h("span", { class: "title-text" }, title);
    return editableTitle({ text: title, hint: "Edit title", label: "Chat title", onDone: paintHead,
      onSave: async (value) => { if (await attempt(() => updateChat(currentWorkspace, sessionId, { title: value }))) chat = { ...chat, title: value }; } });
  };
  // The title is the last part of the breadcrumb, edited in place. A Chat is archived or pinned from the left panel's Chat menu.
  const paintHead = () => { if (view.isConnected) setCrumb([titleView()]); };
  /** @param {import("../../core/api-client.js").ChatUpdate} body */
  const patchChat = async (body) => {
    const saved = await attempt(() => updateChat(currentWorkspace, sessionId, body));
    if (saved) { chat = { ...chat, ...saved }; controls.paint(); }
  };
  // The Tool and its Config can be chosen until the first message; after it only another Config of the same Tool.
  const beforeFirstMessage = () => !hasMessages && loaded && mayWork;
  const toolState = () => resolveToolConfigState({
    agents,
    toolRef: chat?.agent_tool || null,
    configName: chat?.agent_config_name || "",
  });

  // Which controls this Chat has now: before the first message the same as New Chat; after it the Tool Config only to
  // switch a Config of the Tool, the Instruction bar for the next message, and Preset hidden.
  const paintControls = (box, perms, inp) => {
    const first = beforeFirstMessage();
    const closed = !mayWork || inp.disabled;
    const { names } = toolState();
    box.setInstructionsVisible(!perms.question());
    box.setControlState({
      attach: { visible: true, disabled: first ? false : closed },
      preset: { visible: first, disabled: !first },
      toolConfig: { visible: true, disabled: first ? !agents : !(mayWork && names.length > 0 && agents) },
    });
  };

  function applyChat(found, conv) {
    if (found) {
      const headChanged = !chat
        || chat.title !== found.title
        || (chat.agent_tool?.name || null) !== (found.agent_tool?.name || null)
        || (chat.agent_tool?.status || null) !== (found.agent_tool?.status || null)
        || (chat.agent_config_name || null) !== (found.agent_config_name || null);
      const runtimeChanged = (chat?.runtime?.state || "idle") !== (found.runtime?.state || "idle") || (chat?.runtime?.phase || null) !== (found.runtime?.phase || null);
      if (headChanged || runtimeChanged) {
        chat = found;
        if (headChanged) {
          if (!isEditingInlineTitle()) paintHead();
          controls?.paint();
        }
      }
    }
    if (conv.loaded && !loaded) {
      loaded = true;
      controls?.paint();
    }
  }

  const mounted = mountConversation({
    view,
    path: chatPath(""),
    bubble: (m, opts) => messageBubble(m, { chatPath, ...opts }).wrap,
    turnActions: (text) => assistantActions(text, { chatPath }),
    beforeRead: () => getChat(currentWorkspace, sessionId),
    watch: { workspace: currentWorkspace, areas: ["chats"], targets: { chats: [Number(sessionId)] } },
    menus: {
      toolConfig: () => controls.toolConfigMenu(),
      preset: () => controls.presetMenu(),
    },
    mayWork,
    isStopActive: (conv) => conv.waiting,
    composerBase: ({ conv, stopping, sendLock, input }) => {
      const stopMode = mayWork && conv.waiting;
      return {
        mode: stopMode ? "stop" : "send",
        disabled: !mayWork || conv.pending > 0,
        placeholder: !mayWork ? "This credential can only read." : conv.pending > 0 ? "Waiting for your decision…" : "Describe what you want done.",
        sendDisabled: stopMode ? stopping : (!mayWork || conv.pending > 0 || sendLock.busy || !input.value.trim()),
      };
    },
    sendMessage: (body) => postChatMessage(currentWorkspace, sessionId, body),
    cancelRun: () => cancelChat(currentWorkspace, sessionId),
    getInstructionRows: () => controls.getRows(),
    onMeta: applyChat,
    onMessage: () => { if (!hasMessages) { hasMessages = true; controls?.paint(); } },
    onCreated: (type, data) => agentCreated(type, data),
    onEnd: () => { openedKnowledge = false; },
    onInput: () => saveDraft(),
    onAfterSend: () => {
      clearChatDraft(currentWorkspace, sessionId);
      controls.resetAfterSend();
    },
    onAfterCancel: (updated) => { chat = { ...chat, ...updated }; },
    paintControls,
  });

  const { chatBox, permissions, input, resizeInput } = mounted;
  const saveDraft = () => {
    if (!mayWork) return;
    writeChatDraft(currentWorkspace, sessionId, { text: input.value, instructions: controls ? controls.getRows() : [] });
  };

  if (savedDraft?.text) {
    input.value = savedDraft.text;
    resizeInput();
  }

  controls = createChatAgentControls({
    composer: chatBox,
    getAgents: () => agents,
    getPresets: () => presets,
    getTemplates: () => templates,
    getToolState: toolState,
    allowToolChange: beforeFirstMessage,
    allowPreset: beforeFirstMessage,
    isDisabled: () => !mayWork || input.disabled,
    isInstructionsVisible: () => !permissions.question(),
    initialRows: savedDraft ? normalizeInstructionRows(savedDraft.instructions) : [],
    onSelectTool: (name, cfg) => {
      patchChat(name ? { agent_tool_name: name, ...(cfg ? { agent_config_name: cfg } : {}) } : { agent_tool_name: null });
    },
    onSelectConfig: (cfg) => {
      if (cfg !== chat?.agent_config_name) patchChat({ agent_config_name: cfg });
    },
    onApplyPresetTool: (preset) => {
      if (!preset.agent_tool) patchChat({ agent_tool_name: null });
      else if (preset.agent_tool.status === "ok") patchChat({ agent_tool_name: preset.agent_tool.name, ...(preset.agent_config_name ? { agent_config_name: preset.agent_config_name } : {}) });
      else controls.paint(true);
    },
    onPersist: () => saveDraft(),
    onAfterPaint: () => paintControls(chatBox, permissions, input),
  });

  loadAgents().then((found) => { agents = found; controls.paint(); }).catch(() => { agents = null; /* needs the agents permission: the chip stays greyed */ });  // beside the conversation
  Promise.all([loadPresets(), fetchInstructionItems()]).then(([found, knowledge]) => {
    presets = found || [];
    templates = buildTemplates(presets, knowledge);
    controls.paint();
  }).catch(() => {});

  paintHead();
  controls.paint();
  mounted.startWatch();
}

