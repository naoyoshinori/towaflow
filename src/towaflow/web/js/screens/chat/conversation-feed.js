import { isAbort, registerStopper } from "../../core/api.js";
import { h } from "../../ui/dom.js";
import { createThreadAppender, isTool, lastSaid, readEarlierMessages, readLatestMessages, readMessages, readRecentToolMessages, toolOf } from "./timeline.js";
import { liveOutput } from "./live.js";
import { permissionCards } from "./permissions.js";
import { latestScrollTop, messageThread } from "./conversation.js";

const INITIAL_PAGE = 100;

// What a Chat and a Job's Chat tab have in common behind the screen: the saved messages, the Agent's tool calls and
// answered questions, its permission cards and live output, and the chronologically ordered thread (timeline.js).
// Initial load fetches the latest INITIAL_PAGE messages and shows a "Load earlier messages" button when older history
// exists; subsequent reloads fetch only new messages after `last` plus recent tool_call updates (for idle completions).
export function createConversation({ path, bubble, turnActions = null, scroller, thread = messageThread(), thinking = null, indicator = null, streaming = null,
  beforeRead = null, onMessage = null, onChange = null, onPending = null, onDecided = null, onEnd = null, onCreated = null, autoStop = true }) {
  const state = { waiting: false, pending: 0, loaded: false };
  const saved = new Set();  // the tool calls that are saved as messages: the live view does not repeat them
  const byId = new Map();
  let entries = [];
  let last = 0;
  let earliest = 0;
  let hasEarlier = false;
  let loadingEarlier = false;
  let initialized = false;
  let alive = true;
  let reloading = false;
  let dirty = false;
  let turnEnded = false;  // the live stream of this turn ended: it is not opened again until the turn is over for the screen
  let activeTurnId = null;
  let currentPhase = "working";
  let liveHasText = false;
  let liveHasTools = false;
  const append = createThreadAppender(thread, bubble, turnActions ? { turnActions } : undefined);
  const syncTurnUi = () => {
    const isSpinning = state.waiting && currentPhase !== "waiting_background" && !liveHasText;
    append.setTurnState({ activeTurnId, isRunning: state.waiting, isSpinning });
    indicator?.setToolsActive(liveHasTools || append.hasActiveToolGroup());
  };
  let started = false;  // the screen is told of requests once it has begun to read, not while it is being built
  const permissions = permissionCards(path, onDecided, (count) => { state.pending = count; if (started) onPending?.(count); });
  permissions.setCutoff("\uffff");  // an answered question is in the thread from its answer on, never in the cards
  const live = liveOutput(
    path,
    () => { turnEnded = true; reload(); onEnd?.(); },
    () => permissions.refresh(),
    (id) => saved.has(id),
    onCreated,
    (phase) => { currentPhase = phase || "working"; indicator?.setPhase(currentPhase); syncTurnUi(); },
    () => reload(),
    () => reload(),
    (list, { hasText }) => {
      liveHasTools = list.length > 0;
      liveHasText = Boolean(hasText);
      const absorbed = hasText ? (append.setLiveTools([]), false) : append.setLiveTools(list);
      syncTurnUi();
      return absorbed;
    },
    () => { if (alive) followBottom(); },
  );

  const loadEarlierBtn = h("button", { type: "button", class: "btn small", onclick: () => loadEarlier() }, "Load earlier messages");
  const loadEarlierBar = h("div", { class: "load-earlier hidden" }, loadEarlierBtn);
  const syncEarlierBar = () => {
    if (hasEarlier && !loadEarlierBar.isConnected && thread.parentElement) {
      thread.parentElement.insertBefore(loadEarlierBar, thread);
    }
    loadEarlierBar.classList.toggle("hidden", !hasEarlier);
    loadEarlierBtn.disabled = loadingEarlier;
    loadEarlierBtn.textContent = loadingEarlier ? "Loading…" : "Load earlier messages";
  };

  const allMessages = () => [...byId.values()].sort((a, b) => a.id - b.id);

  const ingest = (m, { notify = true, advanceCursor = true } = {}) => {
    const prev = byId.get(m.id);
    byId.set(m.id, m);
    if (advanceCursor && m.id > last) last = m.id;
    if (!earliest || m.id < earliest) earliest = m.id;
    if (isTool(m)) { const id = toolOf(m).call_id; if (id) saved.add(id); }
    if (!prev && notify) onMessage?.(m);
    return !prev;
  };
  let stickToBottom = true;
  let syncingScroll = false;
  let initialScrollFrame = 0;
  const atEnd = () => !scroller || latestScrollTop(scroller) - scroller.scrollTop < 48;
  const toEnd = ({ force = false } = {}) => {
    if (!scroller) return;
    const target = latestScrollTop(scroller);
    // Keep a reader's position if they manually scrolled deeper into the tail to see past an expanded composer or card.
    if (!force && scroller.scrollTop > target) return;
    syncingScroll = true;
    scroller.scrollTop = target;
    syncingScroll = false;
  };
  const followBottom = () => { if (stickToBottom && !loadingEarlier) toEnd(); };
  const onScroll = () => {
    if (loadingEarlier || syncingScroll) return;
    stickToBottom = atEnd();
  };
  if (scroller) scroller.addEventListener("scroll", onScroll, { passive: true });
  const resizeObserver = scroller && typeof ResizeObserver === "function"
    ? new ResizeObserver(() => {
      if (!alive || loadingEarlier || !stickToBottom) return;
      toEnd();
    })
    : null;
  if (resizeObserver) {
    resizeObserver.observe(scroller);
    resizeObserver.observe(thread);
    resizeObserver.observe(live.element);
    resizeObserver.observe(permissions.element);
  }
  const follows = () => (streaming ? streaming() : state.waiting);
  const syncLive = () => {
    if (!alive) { live.stop(); return; }
    if (!follows()) { turnEnded = false; live.stop(); }  // the turn is over for the screen: the view goes now
    else if (!turnEnded) live.start();
  };

  async function loadEarlier() {
    if (!hasEarlier || loadingEarlier || !earliest) return;
    loadingEarlier = true;
    syncEarlierBar();
    try {
      const { items, hasMore } = await readEarlierMessages(path, earliest, INITIAL_PAGE);
      if (!alive) return;
      hasEarlier = hasMore && items.length > 0;
      const prevHeight = scroller ? scroller.scrollHeight : 0;
      for (const m of items) ingest(m, { notify: false });
      append(allMessages(), entries);
      if (scroller) scroller.scrollTop += scroller.scrollHeight - prevHeight;
    } catch (_) {
      // Keep the button enabled so the user can retry.
    } finally {
      loadingEarlier = false;
      syncEarlierBar();
    }
  }

  async function reload() {
    if (reloading) { dirty = true; return; }
    reloading = true;
    started = true;
    try {
      do {
        dirty = false;
        // 1. fetch: nothing on the screen is touched
        const isInitial = !initialized;
        let aborted = false;
        const swallow = (fallback) => (error) => {
          if (isAbort(error)) aborted = true;
          return fallback;
        };
        const [meta, fetched, recentTools, requests] = await Promise.all([
          beforeRead ? Promise.resolve().then(beforeRead).catch(swallow(null)) : null,
          isInitial
            ? readLatestMessages(path, INITIAL_PAGE).catch(swallow({ items: [], hasMore: false }))
            : readMessages(path, last).then((items) => ({ items, hasMore: hasEarlier })).catch(swallow({ items: [], hasMore: hasEarlier })),
          !isInitial && saved.size > 0
            ? readRecentToolMessages(path, 50).catch(swallow([]))
            : Promise.resolve([]),
          permissions.fetchRequests(),  // a reload or a reconnect restores the cards from the record
        ]);
        if (!alive || aborted) return;
        // 2. apply: one block without `await`
        const follow = isInitial || stickToBottom;  // only a reader pinned at the end is carried along
        if (isInitial) {
          initialized = true;
          hasEarlier = fetched.hasMore;
        }
        let tool = false;
        for (const m of fetched.items) if (ingest(m) && isTool(m)) tool = true;
        for (const m of recentTools) if (byId.has(m.id)) ingest(m, { notify: false });
        const messages = allMessages();
        if (meta?.runtime?.state) {
          state.waiting = meta.runtime.state === "running" || meta.runtime.state === "waiting_input";
        } else if (meta?.state) {
          state.waiting = meta.state === "running" || meta.state === "user_input_required";
        } else {
          const said = lastSaid(messages);  // a tool call is not an answer
          state.waiting = Boolean(said && said.role === "user");  // fallback when runtime metadata is not present
        }
        state.loaded = true;
        permissions.applyRequests(requests);
        activeTurnId = meta?.runtime?.active_turn_id ?? null;
        currentPhase = meta?.runtime?.phase ?? meta?.phase ?? "working";
        indicator?.setPhase(currentPhase);
        indicator?.setVisible(state.waiting);
        thinking?.classList.toggle("hidden", !state.waiting);
        if (requests) entries = requests.filter((r) => r.kind === "question" && !["pending", "delivering", "delivery_failed"].includes(r.state)).map((r) => ({ at: r.created_at, kind: "question", request: r }));
        onChange?.(meta);
        syncTurnUi();
        const added = append(messages, entries);
        syncTurnUi();
        syncEarlierBar();
        syncLive();
        if ((tool || added) && follows() && !turnEnded) live.repaint();  // sync live tools with saved/trailing blocks
        if (isInitial) {
          stickToBottom = true;
          toEnd({ force: true });
          if (typeof requestAnimationFrame === "function") {
            if (initialScrollFrame && typeof cancelAnimationFrame === "function") cancelAnimationFrame(initialScrollFrame);
            initialScrollFrame = requestAnimationFrame(() => {
              initialScrollFrame = 0;
              if (alive && stickToBottom) toEnd({ force: true });
            });
          }
        } else if (follow && stickToBottom) {
          toEnd();
        }
      } while (dirty);
    } finally {
      reloading = false;
    }
  }

  function sent(message, { hasInstructions = false } = {}) {
    turnEnded = false;
    activeTurnId = null;
    currentPhase = "working";
    liveHasText = false;
    liveHasTools = false;
    indicator?.setPhase("working");
    indicator?.setVisible(true);
    thinking?.classList.remove("hidden");
    state.waiting = true;
    syncTurnUi();
    // Never advance the GET /messages stream watermark `last` from a single POST response:
    // sibling instruction rows (or concurrent messages) with IDs <= message.id must still be fetched by reload().
    if (ingest(message, { advanceCursor: false })) append(allMessages(), entries);
    syncTurnUi();
    onChange?.();
    if (alive && !streaming) live.start();
    stickToBottom = true;
    toEnd({ force: true });
    if (hasInstructions) reload();
  }

  let unregisterStopper = null;
  function destroy() {
    if (!alive) return;
    alive = false;
    unregisterStopper?.();
    unregisterStopper = null;
    if (initialScrollFrame && typeof cancelAnimationFrame === "function") cancelAnimationFrame(initialScrollFrame);
    initialScrollFrame = 0;
    if (scroller) scroller.removeEventListener("scroll", onScroll);
    resizeObserver?.disconnect();
    live.stop();
    loadEarlierBar.remove();
  }

  if (autoStop) unregisterStopper = registerStopper(destroy);

  return {
    thread, live, permissions, reload, sent, syncLive, destroy,
    get waiting() { return state.waiting; },
    get pending() { return state.pending; },
    get loaded() { return state.loaded; },
  };
}
