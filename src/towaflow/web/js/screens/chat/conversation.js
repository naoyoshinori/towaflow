import { api, attempt } from "../../core/api.js";
import { titleFromMessage } from "../../core/common.js";
import { copyIconButton, h, icon, moreMenu, toast } from "../../ui/dom.js";
import { buildContextRowHead } from "../../ui/context-list.js";
import { saveToKnowledge } from "../knowledge/knowledge-modal.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { can, currentWorkspace, listPath } from "../../core/state.js";

// The look of a conversation, shared by the Chat screen, the Queue's Chat tab and Run History's Chat tab:
// message bubbles, the scrolling thread and the composer under it.

// The shortcut to send, as the keyboard names it.
export const sendHint = () => (/Mac|iPhone|iPad/.test(navigator.platform || "") ? "⌘ Enter to send" : "Ctrl + Enter to send");

// A user message taller than this starts folded, with a toggle under it.
const COLLAPSED_REM = 12;

// Action bar for an Agent's completed turn (or legacy single assistant message): Copy, Add as Task, Save to Knowledge.
export function assistantActions(text, { chatPath = null } = {}) {
  const copy = copyIconButton("Copy", () => text, { class: "small" });
  const items = [];
  if (can("user")) {
    items.push({ text: "Add as Task", onclick: async () => {
      const task = await attempt(() => (chatPath
        ? api("POST", chatPath("/tasks"), { title: titleFromMessage(text), content: text })
        : api("POST", listPath(currentWorkspace, "tasks"), { title: titleFromMessage(text), content: text })));
      if (task) toast(`Added as task #${task.number}`);
    } });
  }
  if (can("user", null)) {
    items.push({ text: "Save to Knowledge", children: TYPES_IN_MENU.map(([type, label]) => ({
      text: label, onclick: () => saveToKnowledge({ type, title: titleFromMessage(text), content: text }),
    })) });
  }
  const menu = items.length ? moreMenu(items, { ariaLabel: "More actions", class: "iconbtn small" }) : null;
  return h("div", { class: "msg-actions", "data-testid": "message-actions" }, copy, menu);
}

// One message: { wrap, bubble }. Under it is a row of icon buttons for user and Agent messages (system notices have none):
// wrote, a menu with Add as Task and Save to Knowledge. With `chatPath` (the Chat screen) a reply becomes a Task through
// the Chat; anywhere else the text itself becomes the Task. Your text and the Agent's are shown as Markdown.
// When `actions` is false (assistant text fragments inside a `.turn-response`), returns just the `.msg` node.
function splitContextMessage(m) {
  const raw = (m.content ?? m.text ?? "").replace(/\r\n/g, "\n").trim();
  if (!raw) return { title: "Instruction", body: "" };
  const nl = raw.indexOf("\n");
  if (nl === -1) return { title: raw, body: raw };
  const title = raw.slice(0, nl).trim().replace(/^#+\s*/, "") || "Instruction";
  const body = raw.slice(nl + 1).replace(/^\n+/, "");
  return { title, body: body || raw };
}

function buildContextRow(m, { open = false } = {}) {
  const { title, body: bodyText } = splitContextMessage(m);
  const body = h("div", { class: "context-body", "data-testid": "msg-context-body", hidden: !open },
    h("div", { class: "context-preview-card md", "data-testid": "context-preview-card" }, renderMarkdown(bodyText)));
  const { head, trigger } = buildContextRowHead({
    title,
    open,
    titleTestId: "msg-context-title",
    titleAttr: title,
  });
  const row = h("div", {
    class: "context-row" + (open ? " is-open" : ""),
    "data-testid": "msg-context-row",
    ...(m.id != null ? { "data-message-id": String(m.id) } : {}),
  }, head, body);
  trigger.addEventListener("click", () => {
    const nextOpen = !row.classList.contains("is-open");
    row.classList.toggle("is-open", nextOpen);
    trigger.setAttribute("aria-expanded", String(nextOpen));
    body.hidden = !nextOpen;
    const bubble = row.closest(".msg.user");
    if (bubble) bubble.classList.toggle("has-open-context", Boolean(bubble.querySelector(".context-row.is-open")));
  });
  return row;
}

// Synchronizes the upper `--wash` context rows inside a `.msg.user` card while preserving open states.
export function syncBubbleContexts(bubble, contextMessages) {
  if (!bubble) return;
  const list = (contextMessages || []).filter(Boolean);
  let container = bubble.querySelector(":scope > .context-list");
  if (!list.length) {
    container?.remove();
    bubble.classList.remove("has-contexts", "has-open-context");
    return;
  }
  const openIds = new Set();
  if (container) {
    for (const row of container.querySelectorAll(".context-row.is-open")) {
      if (row.dataset.messageId) openIds.add(row.dataset.messageId);
    }
  } else {
    container = h("div", { class: "context-list context-list--flat", "data-testid": "msg-contexts" });
    bubble.prepend(container);
  }
  const rows = list.map((m) => buildContextRow(m, { open: m.id != null && openIds.has(String(m.id)) }));
  container.replaceChildren(...rows);
  bubble.classList.add("has-contexts");
  bubble.classList.toggle("has-open-context", rows.some((r) => r.classList.contains("is-open")));
}

export function isStoppedNotice(m) {
  return m.role === "system" && m.payload?.reason === "cancelled";
}

export function messageBubble(m, { chatPath = null, actions = true, contexts = [] } = {}) {
  const text = m.content ?? m.text ?? "";
  if (isStoppedNotice(m)) {
    const line = h("div", { class: "log-line turn-stopped", "data-testid": "msg-turn-stopped" }, text);
    return { bubble: line, wrap: line };
  }
  if (m.kind === "auto_followup") {
    const attemptNum = m.payload?.attempt;
    const maxAttempts = m.payload?.max_attempts;
    const suffix = attemptNum > 1 && maxAttempts ? ` (${attemptNum}/${maxAttempts})` : "";
    const line = h("div", { class: "log-line auto-followup", "data-testid": "msg-auto-followup" }, text + suffix);
    return { bubble: line, wrap: line };
  }
  if (m.kind === "instruction") {
    const card = h("div", { class: "msg user md has-contexts is-context-only" });
    syncBubbleContexts(card, [m]);
    const wrap = h("div", { class: "msg-wrap user", "data-testid": "message-wrap-user" }, card);
    return { bubble: card, wrap };
  }
  const markdown = m.role === "user" || m.role === "agent" || m.role === "assistant";
  const rendered = markdown ? renderMarkdown(text) : text;
  const body = m.role === "user" ? h("div", { class: "msg-body", "data-testid": "message-body" }, rendered) : null;  // the part that is folded
  const inner = m.role === "user" ? h("div", { class: "msg-user-content" }, body) : rendered;
  const bubble = h("div", { class: `msg ${m.role}${markdown ? " md" : ""}`, "data-testid": "chat-message" }, inner);
  if (m.role === "user" && contexts.length) syncBubbleContexts(bubble, contexts);
  if (!actions) return { bubble, wrap: bubble };
  if (m.role === "system") return { bubble, wrap: h("div", { class: "msg-wrap system", "data-testid": "message-wrap-system" }, bubble) };
  const copy = copyIconButton("Copy", () => text, { class: "small" });
  const items = markdown ? messageMenuItems(m, text, chatPath) : [];
  const menu = items.length ? moreMenu(items, { ariaLabel: "More actions", class: "iconbtn small" }) : null;
  const wrap = h("div", { class: `msg-wrap ${m.role}`, "data-testid": `message-wrap-${m.role}` }, bubble, h("div", { class: "msg-actions", "data-testid": "message-actions" }, copy, menu));
  if (m.role === "user") foldWhenLong(bubble, body);
  return { bubble, wrap };
}

function messageMenuItems(m, text, chatPath) {
  const items = [];
  if (can("user")) {
    items.push({ text: "Add as Task", onclick: async () => {
      const viaChat = chatPath && m.id && m.role !== "user";  // the Chat turns one of its replies into a Task
      const task = await attempt(() => (viaChat
        ? api("POST", chatPath("/tasks"), { message_id: m.id })
        : api("POST", listPath(currentWorkspace, "tasks"), { title: titleFromMessage(text), content: text })));
      if (task) toast(`Added as task #${task.number}`);
    } });
  }
  if (can("user", null)) {
    items.push({ text: "Save to Knowledge", children: TYPES_IN_MENU.map(([type, label]) => ({
      text: label, onclick: () => saveToKnowledge({ type, title: titleFromMessage(text), content: text }),
    })) });
  }
  return items;
}
const TYPES_IN_MENU = [["instruction", "Instruction"], ["task", "Task template"], ["preset", "Preset"], ["note", "Note"]];

// The text of a long message of yours is folded to COLLAPSED_REM, with a Show more / Show less button at the end of the
// frame; a short one is left alone. The height is read once the bubble has a layout (it may be built in a hidden tab).
// Shared ResizeObserver so long threads do not allocate one observer per user message.
const foldCallbacks = new WeakMap();
const foldObserver = typeof ResizeObserver === "function"
  ? new ResizeObserver((entries) => {
    for (const entry of entries) {
      const cb = foldCallbacks.get(entry.target);
      if (cb) cb();
    }
  })
  : null;

function foldWhenLong(bubble, body) {
  if (!foldObserver) return;
  const limit = () => COLLAPSED_REM * Number.parseFloat(getComputedStyle(document.documentElement).fontSize || "16");
  const check = () => {
    if (!bubble.isConnected || body.clientHeight === 0) return;
    foldObserver.unobserve(bubble);
    foldCallbacks.delete(bubble);
    if (body.scrollHeight <= limit() + 1) return;
    bubble.classList.add("is-collapsed");
    const toggle = h("button", { type: "button", class: "btn msg-expand", "aria-expanded": "false" }, "Show more");
    toggle.addEventListener("click", () => {
      const folded = bubble.classList.toggle("is-collapsed");
      toggle.textContent = folded ? "Show more" : "Show less";
      toggle.setAttribute("aria-expanded", String(!folded));
    });
    bubble.append(toggle);  // inside the frame, after the text
  };
  foldCallbacks.set(bubble, check);
  foldObserver.observe(bubble);
}

// Shared circular spinner indicator for running Agent execution in Chat and Job conversations.
export function runningIndicator() {
  const spin = h("span", { class: "spin", "aria-hidden": "true" });
  const label = h("span", { class: "thinking-label hidden" });
  const element = h("div", { class: "thinking hidden", role: "status", "aria-live": "polite" }, spin, label);
  let currentPhase = "working";
  let visible = false;
  let toolsActive = false;
  const render = () => {
    const isBg = currentPhase === "waiting_background";
    element.classList.toggle("thinking-bg", isBg);
    label.textContent = isBg ? "Waiting for background command…" : "";
    label.classList.toggle("hidden", !isBg);
    element.setAttribute("aria-label", isBg ? "Waiting for background command…" : "Thinking…");
    // Avoid duplicate spinners while an active tool group already shows its own running spinner.
    const show = visible && (isBg || !toolsActive);
    element.classList.toggle("hidden", !show);
  };
  render();
  return {
    element,
    setPhase(phase) {
      const next = phase === "waiting_background" ? "waiting_background" : "working";
      if (next === currentPhase) return;
      currentPhase = next;
      render();
    },
    setVisible(next) {
      visible = Boolean(next);
      render();
    },
    setToolsActive(active) {
      const next = Boolean(active);
      if (next === toolsActive) return;
      toolsActive = next;
      render();
    },
  };
}

// Logical bottom of a conversation scroller: places the end of the thread right above the minimal composer,
// excluding the fixed `.scroll::after` overscroll tail used to read past an expanded composer or card.
export function latestScrollTop(scroller) {
  if (!scroller) return 0;
  const tail = Number.parseFloat(getComputedStyle(scroller, "::after").height) || 0;
  return Math.max(0, scroller.scrollHeight - tail - scroller.clientHeight);
}

// Floating "scroll to latest" button shown when the reader scrolls up away from the bottom of a conversation.
export function scrollToBottomButton(scroller) {
  const button = h("button", {
    type: "button",
    class: "scroll-bottom-btn hidden",
    title: "Scroll to latest",
    "aria-label": "Scroll to latest",
    onclick: () => scroller.scrollTo({ top: latestScrollTop(scroller), behavior: "smooth" }),
  }, icon("down"));
  const update = () => {
    const away = latestScrollTop(scroller) - scroller.scrollTop > 120;
    button.classList.toggle("hidden", !away);
  };
  scroller.addEventListener("scroll", update, { passive: true });
  return {
    element: button,
    update,
    destroy: () => scroller.removeEventListener("scroll", update),
  };
}

// The thread of a Job's conversation (read from the server as { role, text }).
export const messageThread = (messages = []) => h("div", { class: "thread-messages", "data-testid": "chat-thread", "aria-live": "polite" }, ...messages.map((m) => messageBubble(m).wrap));

// Shared floating-composer stage used by the Chat screen, Queue Chat tab, and Run History Chat tab.
// The thread scrolls in `.scroll` with fixed bottom clearance for the minimal composer; `.chat-dock` floats
// over the bottom edge so growing the composer overlays the conversation without shifting it.
export function createChatStage({ scrollButton = true } = {}) {
  const scroller = h("div", { class: "scroll", "data-testid": "chat-scroll" });
  const scrollBottom = scrollButton ? scrollToBottomButton(scroller) : null;
  const dockBody = h("div", { class: "chat-dock-body" });
  const dock = h("div", { class: "chat-dock", "data-testid": "chat-dock" }, scrollBottom ? scrollBottom.element : null, dockBody);
  const element = h("div", { class: "chat-col" }, scroller, dock);
  const setDock = (...nodes) => {
    dockBody.replaceChildren(...nodes.filter(Boolean));
  };
  return {
    element,
    scroller,
    dock,
    dockBody,
    scrollBottom,
    setDock,
    destroy: () => scrollBottom?.destroy(),
  };
}

// The message box grows with what is typed and, when it spans several lines, the controls stay at its bottom. It is
// the same box on the New Chat screen, the Chat screen, the Queue's Chat tab and Run History. Returns the resize, for a
// caller that changes the value itself (an input event does not follow).
export function setupComposerInput(input) {
  const resize = () => {
    input.style.height = "auto";
    const maxHeight = Number.parseFloat(getComputedStyle(input).maxHeight) || Infinity;
    const height = Math.min(input.scrollHeight, maxHeight);
    input.style.height = `${height}px`;
    input.style.overflowY = input.scrollHeight > maxHeight ? "auto" : "hidden";
    const lineHeight = Number.parseFloat(getComputedStyle(input).lineHeight) || 24;
    input.closest(".composer")?.classList.toggle("multiline", height > lineHeight + 1);
  };
  input.addEventListener("input", resize);
  return resize;
}

// The box to write in, and under it (outside the frame) the Agent at the left and the shortcut at the right.
// `tools` are the buttons before Send, inside the frame.
export function composerBox({ input, send, tools = [], agent = null, off = false, header = null }) {
  const leftControls = (Array.isArray(agent) ? agent : [agent]).filter(Boolean);
  const body = h("div", { class: "composer-body" }, input);
  const toolbar = h("div", { class: "composer-toolbar", "data-testid": "composer-toolbar" },
    h("div", { class: "composer-toolbar-left", "data-testid": "composer-toolbar-left" }, ...leftControls),
    h("div", { class: "composer-toolbar-right" }, ...tools, send));
  return h("div", { class: "composer-wrap", "data-testid": "composer-wrap" },
    h("div", { class: "composer" + (off ? " off" : ""), "data-testid": "composer" }, header, body, toolbar),
    off ? null : h("div", { class: "composer-foot" }, h("span", { class: "send-hint" }, sendHint())));
}
