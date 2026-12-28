import { registerStopper } from "../../core/api.js";
import { h } from "../../ui/dom.js";
import { renderMarkdown } from "../../ui/markdown.js";
import { isHiddenToolCall, syncToolRows, toolGroup } from "./tool-log.js";

// Live output of a running Agent turn (a Chat or a Job): what the Agent writes while it works, shown as it arrives.
// stdout is rendered as throttled Markdown (without Mermaid diagrams) while the turn runs; the saved message replaces it
// when the turn ends, diagrams included. stderr is shown apart and labelled, never as the answer. This is a view: the
// persisted messages stay authoritative and the caller reloads them when the turn ends.
// Tool activity is updated incrementally per call_id inside a single tool-group (batched per frame).
const ENDING = new Set(["agent.completed", "agent.failed", "agent.cancelled"]);
const MARKDOWN_INTERVAL_MS = 120;

export function liveOutput(path, onEnd, onRequest = null, saved = (_id) => false, onCreated = null, onStatus = null, onReset = null, onError = null, onTools = null, onUpdate = null) {
  const out = h("div", { class: "live-out md", "aria-live": "off" });
  const errLabel = h("small", { class: "live-err-label" }, "Error output");
  const err = h("pre", { class: "live-err" });
  const errBox = h("div", { class: "live-errbox hidden" }, errLabel, err);
  const activity = h("div", { class: "live-tools hidden", "aria-label": "Tool activity" });
  const element = h("div", { class: "live hidden", "aria-label": "Live output of the Agent" }, out, activity, errBox);
  const parts = new Map();  // part ID -> text; a Command Agent has one part, ""
  const tools = new Map();  // call ID -> { call_id, tool, status, title, input? }
  let stdout = "";
  let renderedStdout = "";
  let source = null;
  let textTimer = 0;
  let toolsFrame = 0;
  let lastMarkdownAt = 0;
  let pendingErr = [];  // stderr chunks of the batch
  let hasText = false;
  let toolsAbsorbed = false;
  // A call that is saved as a message is shown there, not here (`saved` says by call ID).
  const shownTools = () => [...tools].filter(([id, t]) => !saved(id) && !isHiddenToolCall(t)).map(([, t]) => t);
  const reveal = () => element.classList.toggle("hidden", !hasText && !err.textContent && (toolsAbsorbed || !shownTools().length));
  const paintText = () => {
    const prevHasText = hasText;
    if (stdout !== renderedStdout) {
      renderedStdout = stdout;
      if (/\S/.test(stdout)) out.replaceChildren(renderMarkdown(stdout, { diagrams: false }));
      else out.replaceChildren();
    }
    if (pendingErr.length) { err.textContent += pendingErr.join(""); pendingErr = []; errBox.classList.remove("hidden"); }
    hasText = /\S/.test(stdout);
    lastMarkdownAt = Date.now();
    if (prevHasText !== hasText) paintToolsNow();
    else { reveal(); onUpdate?.(); }
  };
  const paintToolsNow = () => {
    const list = shownTools();
    const existing = activity.querySelector(":scope > details.tool-group");
    toolsAbsorbed = Boolean(onTools?.(list, { hasText }));
    if (!list.length || toolsAbsorbed) {
      if (existing) activity.replaceChildren();
      activity.classList.add("hidden");
      reveal();
      onUpdate?.();
      return;
    }
    if (existing) {
      syncToolRows(existing, list, { live: true });
    } else {
      activity.replaceChildren(toolGroup(list, { live: true }));
    }
    activity.classList.remove("hidden");
    reveal();
    onUpdate?.();
  };
  const scheduleTools = () => {
    if (toolsFrame) return;
    if (typeof requestAnimationFrame !== "function") { paintToolsNow(); return; }
    toolsFrame = requestAnimationFrame(() => { toolsFrame = 0; paintToolsNow(); });
  };
  // Chunks that arrive within MARKDOWN_INTERVAL_MS become one Markdown render pass.
  const scheduleText = () => {
    if (textTimer) return;
    const elapsed = Date.now() - lastMarkdownAt;
    const delay = elapsed >= MARKDOWN_INTERVAL_MS ? 0 : MARKDOWN_INTERVAL_MS - elapsed;
    textTimer = setTimeout(() => { textTimer = 0; paintText(); }, delay);
  };
  const text = () => { stdout = [...parts.values()].filter(Boolean).join("\n\n"); scheduleText(); };
  const reset = () => {
    if (textTimer) { clearTimeout(textTimer); textTimer = 0; }
    if (toolsFrame && typeof cancelAnimationFrame === "function") cancelAnimationFrame(toolsFrame);
    toolsFrame = 0;
    pendingErr = [];
    parts.clear(); tools.clear(); stdout = ""; renderedStdout = ""; err.textContent = ""; errBox.classList.add("hidden");
    out.replaceChildren();
    hasText = false;
    paintToolsNow();
  };
  const disconnect = () => { if (source) { source.close(); source = null; } };  // the view stays as it is
  const stop = () => { disconnect(); reset(); };  // the view is emptied: what was saved is in the thread
  // The turn is over: the last text is shown whole and the view stays until the caller has read what was saved and
  // replaces it (`stop`), so nothing disappears before the saved message is there.
  const finish = () => {
    if (textTimer) { clearTimeout(textTimer); textTimer = 0; }
    if (toolsFrame && typeof cancelAnimationFrame === "function") { cancelAnimationFrame(toolsFrame); toolsFrame = 0; }
    paintText();
    paintToolsNow();
    disconnect();
    onEnd?.();
  };
  const on = (type, handler) => source.addEventListener(type, (event) => {
    let data = {};
    try { if (event.data) data = JSON.parse(event.data); } catch (_) { return; }  // a frame that is not JSON is skipped, like in events.js
    handler(data);
  });
  function start() {
    if (source || typeof EventSource === "undefined") return;
    reset();
    source = new EventSource("/api/v1" + path + "/agent-events", { withCredentials: true });
    on("agent.text.delta", (d) => { const key = d.part_id || ""; parts.set(key, (parts.get(key) || "") + (d.text || "")); text(); });
    on("agent.text.snapshot", (d) => { parts.set(d.part_id || "", d.text || ""); text(); });
    on("agent.status", (d) => onStatus?.(d.phase || "working"));
    ["agent.tool.started", "agent.tool.updated", "agent.tool.completed"].forEach((type) => on(type, (d) => {
      if (d.call_id) {
        const prev = tools.get(d.call_id);
        const tool = (d.tool && d.tool !== "tool") ? d.tool : (prev?.tool || d.tool);
        const title = d.title || prev?.title;
        const input = d.input || prev?.input;
        tools.set(d.call_id, {
          call_id: d.call_id,
          tool,
          status: d.status || prev?.status,
          title,
          ...(input ? { input } : {}),
        });
      }
      scheduleTools();
    }));
    ["agent.request.asked", "agent.request.settled"].forEach((type) => on(type, () => onRequest?.()));
    ["agent.task.created", "agent.task.updated", "agent.knowledge.created", "agent.knowledge.updated"].forEach((type) => on(type, (d) => onCreated?.(type, d)));  // what the Agent registered in this turn
    on("agent.stderr.delta", (d) => { if (d.text) { pendingErr.push(d.text); scheduleText(); } });
    on("reset", () => { reset(); onReset?.(); });
    on("idle", () => { stop(); });
    ENDING.forEach((type) => on(type, finish));
    source.onerror = () => {
      if (source && source.readyState === EventSource.CLOSED) {
        disconnect();
        onError?.();
      }
    };
  }
  registerStopper(stop);  // leaving the screen closes the stream
  return { element, start, stop, disconnect, repaint: paintToolsNow };
}
