import { api } from "../../core/api.js";
import { h } from "../../ui/dom.js";
import { assistantActions, isStoppedNotice, syncBubbleContexts } from "./conversation.js";
import { questionLog } from "./permissions.js";
import { appendToolRows, isHiddenToolCall, syncToolRows, toolGroup } from "./tool-log.js";
import {
  callSignature,
  compareItems,
  isAgentText,
  isAutoFollowup,
  isInstruction,
  isRequestEvent,
  isTool,
  isUserText,
  lastSaid,
  rankOf,
  toolOf,
} from "./timeline-logic.js";

export {
  isAgentText,
  isAutoFollowup,
  isInstruction,
  isRequestEvent,
  isTool,
  isUserText,
  lastSaid,
  toolOf,
};

// What an Agent did between the messages of a Chat or a Job: its tool calls are messages with the role "tool" (one
// per call, saved when it finished), and the questions it asked are the answered requests. Both are shown in the order
// they happened, so the conversation reads the same after a reload and after the turn ended (or was cancelled).
// Permissions are not part of it: they are a popup that goes away once decided.
// `path` is the Chat or the Job (".../chats/3", ".../jobs/7"). A Chat, a Job's Chat tab and Run History share this.
// The saved messages of a Chat or a Job after `afterId`, all of them: a page holds at most 500, and the Agent's tool calls
// are messages too, so a long conversation takes more than one.
export async function readMessages(path, afterId = 0) {
  const PAGE = 500;
  const all = [];
  for (let from = afterId; ; ) {
    const res = await api("GET", `${path}/messages?limit=${PAGE}` + (from ? `&after_id=${from}` : ""));
    const page = res.items || [];
    all.push(...page);
    if (!res.page_info?.has_more || !page.length) return all;
    from = res.page_info.next_after_id ?? Math.max(...page.map((m) => m.id));
  }
}

// Latest N messages of a conversation (ascending order), plus whether older messages exist before them.
export async function readLatestMessages(path, limit = 100) {
  const res = await api("GET", `${path}/messages?limit=${limit}&tail=true`);
  return { items: res.items || [], hasMore: Boolean(res.page_info?.has_more) };
}

// Older N messages strictly before `beforeId` (ascending order), plus whether even older messages exist.
export async function readEarlierMessages(path, beforeId, limit = 100) {
  const res = await api("GET", `${path}/messages?limit=${limit}&before_id=${beforeId}`);
  return { items: res.items || [], hasMore: Boolean(res.page_info?.has_more) };
}

// Recent tool_call messages (used to pick up in-place updates such as idle background tool completions).
export async function readRecentToolMessages(path, limit = 50) {
  const res = await api("GET", `${path}/messages?limit=${limit}&tail=true&kind=tool_call`);
  return res.items || [];
}

const userGroupKey = (message) => (message.turn_id ? `turn:${message.turn_id}` : (message.created_at ? `ts:${message.created_at}` : null));

const line = (entry) => questionLog(entry.request);

// Chronologically ordered list of `single` and `tools` blocks inside a container (a `.turn-body` or top-level thread),
// supporting incremental insertion, tool-group merging/splitting, and live running tool absorption.
function createBlockList(container, renderSingle, seenMessages) {
  /** @type {Array<{ kind: "single", item: any, node: HTMLElement } | { kind: "tools", items: any[], node: HTMLElement }>} */
  const blocks = [];
  let attachedBlock = null;
  let attachedLive = [];
  let trailingActive = false;

  const firstKey = (block) => (block.kind === "tools" ? block.items[0] : block.item);
  const lastKey = (block) => (block.kind === "tools" ? block.items[block.items.length - 1] : block.item);

  const renderToolsBlock = (block, liveCalls = []) => {
    const savedIds = new Set(block.items.map((x) => x.call?.call_id).filter(Boolean));
    const extra = liveCalls.filter((c) => !c.call_id || !savedIds.has(c.call_id));
    const combined = [...block.items.map((x) => x.call), ...extra];
    const isTrailingSpin = trailingActive && blocks[blocks.length - 1] === block;
    syncToolRows(block.node, combined, { live: extra.length > 0 || isTrailingSpin });
    return extra.length > 0;
  };

  const detachLive = () => {
    if (!attachedBlock) return;
    const prev = attachedBlock;
    attachedBlock = null;
    attachedLive = [];
    renderToolsBlock(prev, []);
  };

  function insertItem(item) {
    const lastBlock = blocks[blocks.length - 1];
    if (!lastBlock || compareItems(lastKey(lastBlock), item) <= 0) {
      if (item.call && lastBlock?.kind === "tools") {
        lastBlock.items.push(item);
        if (lastBlock === attachedBlock || trailingActive) renderToolsBlock(lastBlock, lastBlock === attachedBlock ? attachedLive : []);
        else appendToolRows(lastBlock.node, [item.call], lastBlock.items.map((x) => x.call));
        return lastBlock;
      }
      const prevTrailing = lastBlock?.kind === "tools" ? lastBlock : null;
      detachLive();
      if (item.call) {
        const node = toolGroup([item.call], { live: trailingActive });
        /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
        const block = { kind: "tools", items: [item], node };
        blocks.push(block);
        container.append(node);
        return block;
      }
      const node = renderSingle(item);
      /** @type {{ kind: "single", item: any, node: HTMLElement }} */
      const block = { kind: "single", item, node };
      blocks.push(block);
      container.append(node);
      if (prevTrailing && trailingActive) renderToolsBlock(prevTrailing, []);
      return block;
    }

    let idx = blocks.findIndex((b) => compareItems(lastKey(b), item) > 0);
    if (idx === -1) idx = blocks.length;
    const target = blocks[idx];

    if (item.call) {
      if (target?.kind === "tools" && (compareItems(firstKey(target), item) <= 0 || blocks[idx - 1]?.kind !== "tools")) {
        target.items.push(item);
        target.items.sort(compareItems);
        if (target === attachedBlock || (trailingActive && blocks[blocks.length - 1] === target)) {
          renderToolsBlock(target, target === attachedBlock ? attachedLive : []);
        } else {
          syncToolRows(target.node, target.items.map((x) => x.call));
        }
        return target;
      }
      const prev = blocks[idx - 1];
      if (prev?.kind === "tools") {
        prev.items.push(item);
        prev.items.sort(compareItems);
        if (prev === attachedBlock || (trailingActive && blocks[blocks.length - 1] === prev)) {
          renderToolsBlock(prev, prev === attachedBlock ? attachedLive : []);
        } else {
          syncToolRows(prev.node, prev.items.map((x) => x.call));
        }
        return prev;
      }
      const node = toolGroup([item.call]);
      /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
      const block = { kind: "tools", items: [item], node };
      blocks.splice(idx, 0, block);
      container.insertBefore(node, target ? target.node : null);
      return block;
    }

    if (target?.kind === "tools" && compareItems(firstKey(target), item) < 0) {
      if (target === attachedBlock) detachLive();
      const beforeItems = target.items.filter((x) => compareItems(x, item) <= 0);
      const afterItems = target.items.filter((x) => compareItems(x, item) > 0);
      target.items = beforeItems;
      syncToolRows(target.node, beforeItems.map((x) => x.call));

      const singleNode = renderSingle(item);
      /** @type {{ kind: "single", item: any, node: HTMLElement }} */
      const singleBlock = { kind: "single", item, node: singleNode };

      const afterNode = toolGroup(afterItems.map((x) => x.call));
      /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
      const afterBlock = { kind: "tools", items: afterItems, node: afterNode };
      for (const moved of afterItems) {
        const rec = seenMessages.get(moved.id);
        if (rec) rec.block = afterBlock;
      }

      const nextNode = target.node.nextSibling;
      container.insertBefore(singleNode, nextNode);
      container.insertBefore(afterNode, nextNode);
      blocks.splice(idx + 1, 0, singleBlock, afterBlock);
      if (trailingActive && blocks[blocks.length - 1] === afterBlock) renderToolsBlock(afterBlock, []);
      return singleBlock;
    }

    const node = renderSingle(item);
    /** @type {{ kind: "single", item: any, node: HTMLElement }} */
    const block = { kind: "single", item, node };
    blocks.splice(idx, 0, block);
    container.insertBefore(node, target ? target.node : null);
    return block;
  }

  function updateToolBlock(block) {
    if (block === attachedBlock || (trailingActive && blocks[blocks.length - 1] === block)) {
      renderToolsBlock(block, block === attachedBlock ? attachedLive : []);
    } else {
      syncToolRows(block.node, block.items.map((x) => x.call));
    }
  }

  function setLiveTools(calls) {
    const list = calls || [];
    const lastBlock = blocks[blocks.length - 1];
    if (attachedBlock && (attachedBlock !== lastBlock || !list.length)) detachLive();
    if (!list.length || lastBlock?.kind !== "tools") return false;
    attachedBlock = lastBlock;
    attachedLive = list;
    const hasExtra = renderToolsBlock(lastBlock, list);
    if (!hasExtra) {
      attachedBlock = null;
      attachedLive = [];
      return false;
    }
    return true;
  }

  function setTrailingActive(active) {
    const next = Boolean(active);
    const lastBlock = blocks[blocks.length - 1];
    if (trailingActive !== next) {
      trailingActive = next;
      if (lastBlock?.kind === "tools") {
        renderToolsBlock(lastBlock, lastBlock === attachedBlock ? attachedLive : []);
      }
    }
    return trailingActive && lastBlock?.kind === "tools";
  }

  return { blocks, insertItem, updateToolBlock, setLiveTools, setTrailingActive, detachLive };
}

// The thread of a Chat or a Job's Chat tab that keeps items in strict chronological order without redrawing unchanged
// DOM nodes: what the person opened, selected or scrolled to stays as it is.
// - Agent-side items that share a `turn_id` (tool calls, answered questions, assistant text fragments) are grouped into
//   one `.msg-wrap.assistant.turn-response` container. Its action bar (Copy / Add as Task / Save to Knowledge) appears
//   once at the bottom ONLY after the turn ends, and targets all assistant text messages of that turn (excluding tools).
// - User messages, system notices, and legacy messages without `turn_id` render directly at top level.
export function createThreadAppender(container, bubble, { turnActions = (text) => assistantActions(text) } = {}) {
  const seenMessages = new Map();  // message id -> { list, block, item, sig }
  const seenRequests = new Set();
  const turnById = new Map();  // turn_id -> TurnBlock
  const userBlocksByKey = new Map();  // userGroupKey -> single top block for user text
  const orphanBlocksByKey = new Map();  // userGroupKey -> standalone context-only top block
  /** @type {Array<{ kind: "single", item: any, node: HTMLElement } | { kind: "tools", items: any[], node: HTMLElement } | { kind: "turn", turnId: string, items: any[], assistantItems: any[], stopped: boolean, body: HTMLElement, node: HTMLElement, list: ReturnType<typeof createBlockList>, actionsNode: HTMLElement | null, actionsText: string }>} */
  const topBlocks = [];
  let activeTurnId = null;
  let isRunning = false;
  let turnSpinning = false;
  let attachedLiveList = null;
  let spinningList = null;

  const firstKey = (block) => (block.kind === "single" ? block.item : block.items[0]);
  const lastKey = (block) => (block.kind === "single" ? block.item : block.items[block.items.length - 1]);

  const turnIdOf = (item) => {
    if (item.message) {
      if ((item.call || isAgentText(item.message) || isAutoFollowup(item.message) || isStoppedNotice(item.message)) && item.message.turn_id) return item.message.turn_id;
      return null;
    }
    if (item.entry) return item.entry.request?.turn_id || null;
    return null;
  };

  const renderTopSingle = (item) => (item.entry ? line(item.entry) : bubble(item.message, item.contexts?.length ? { contexts: item.contexts.map((x) => x.message) } : undefined));
  const renderTurnSingle = (item) => (item.entry ? line(item.entry) : bubble(item.message, { actions: false }));

  const isTurnActive = (turnBlock) => {
    if (activeTurnId) return turnBlock.turnId === activeTurnId;
    return isRunning && topBlocks[topBlocks.length - 1] === turnBlock;
  };

  const syncTurnActions = (turnBlock) => {
    const active = isTurnActive(turnBlock);
    const combinedText = [...turnBlock.assistantItems]
      .sort(compareItems)
      .map((x) => (x.message.content ?? x.message.text ?? "").trim())
      .filter(Boolean)
      .join("\n\n");
    if (active || turnBlock.stopped || !combinedText) {
      if (turnBlock.actionsNode) {
        turnBlock.actionsNode.remove();
        turnBlock.actionsNode = null;
        turnBlock.actionsText = "";
      }
      return;
    }
    if (!turnBlock.actionsNode || turnBlock.actionsText !== combinedText) {
      const next = turnActions(combinedText);
      if (turnBlock.actionsNode) turnBlock.actionsNode.replaceWith(next);
      else turnBlock.node.append(next);
      turnBlock.actionsNode = next;
      turnBlock.actionsText = combinedText;
    }
  };

  const syncAllTurnActions = () => {
    for (const turnBlock of turnById.values()) syncTurnActions(turnBlock);
  };

  function insertTopBlock(block, anchorItem) {
    const lastBlock = topBlocks[topBlocks.length - 1];
    if (!lastBlock || compareItems(lastKey(lastBlock), anchorItem) <= 0) {
      topBlocks.push(block);
      container.append(block.node);
      return;
    }
    let idx = topBlocks.findIndex((b) => compareItems(lastKey(b), anchorItem) > 0);
    if (idx === -1) idx = topBlocks.length;
    const target = topBlocks[idx];
    topBlocks.splice(idx, 0, block);
    container.insertBefore(block.node, target ? target.node : null);
  }

  function insertLegacyTopItem(item) {
    const lastBlock = topBlocks[topBlocks.length - 1];
    if (!lastBlock || compareItems(lastKey(lastBlock), item) <= 0) {
      if (item.call && lastBlock?.kind === "tools") {
        lastBlock.items.push(item);
        appendToolRows(lastBlock.node, [item.call], lastBlock.items.map((x) => x.call));
        return { list: null, block: lastBlock };
      }
      if (item.call) {
        const node = toolGroup([item.call]);
        /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
        const block = { kind: "tools", items: [item], node };
        topBlocks.push(block);
        container.append(node);
        return { list: null, block };
      }
      const node = renderTopSingle(item);
      /** @type {{ kind: "single", item: any, node: HTMLElement }} */
      const block = { kind: "single", item, node };
      topBlocks.push(block);
      container.append(node);
      return { list: null, block };
    }

    let idx = topBlocks.findIndex((b) => compareItems(lastKey(b), item) > 0);
    if (idx === -1) idx = topBlocks.length;
    const target = topBlocks[idx];

    if (item.call) {
      if (target?.kind === "tools" && (compareItems(firstKey(target), item) <= 0 || topBlocks[idx - 1]?.kind !== "tools")) {
        target.items.push(item);
        target.items.sort(compareItems);
        syncToolRows(target.node, target.items.map((x) => x.call));
        return { list: null, block: target };
      }
      const prev = topBlocks[idx - 1];
      if (prev?.kind === "tools") {
        prev.items.push(item);
        prev.items.sort(compareItems);
        syncToolRows(prev.node, prev.items.map((x) => x.call));
        return { list: null, block: prev };
      }
      const node = toolGroup([item.call]);
      /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
      const block = { kind: "tools", items: [item], node };
      topBlocks.splice(idx, 0, block);
      container.insertBefore(node, target ? target.node : null);
      return { list: null, block };
    }

    if (target?.kind === "tools" && compareItems(firstKey(target), item) < 0) {
      const beforeItems = target.items.filter((x) => compareItems(x, item) <= 0);
      const afterItems = target.items.filter((x) => compareItems(x, item) > 0);
      target.items = beforeItems;
      syncToolRows(target.node, beforeItems.map((x) => x.call));

      const singleNode = renderTopSingle(item);
      /** @type {{ kind: "single", item: any, node: HTMLElement }} */
      const singleBlock = { kind: "single", item, node: singleNode };

      const afterNode = toolGroup(afterItems.map((x) => x.call));
      /** @type {{ kind: "tools", items: any[], node: HTMLElement }} */
      const afterBlock = { kind: "tools", items: afterItems, node: afterNode };
      for (const moved of afterItems) {
        const rec = seenMessages.get(moved.id);
        if (rec) rec.block = afterBlock;
      }

      const nextNode = target.node.nextSibling;
      container.insertBefore(singleNode, nextNode);
      container.insertBefore(afterNode, nextNode);
      topBlocks.splice(idx + 1, 0, singleBlock, afterBlock);
      return { list: null, block: singleBlock };
    }

    const node = renderTopSingle(item);
    /** @type {{ kind: "single", item: any, node: HTMLElement }} */
    const block = { kind: "single", item, node };
    topBlocks.splice(idx, 0, block);
    container.insertBefore(node, target ? target.node : null);
    return { list: null, block };
  }

  function insertItem(item) {
    const turnId = turnIdOf(item);
    if (!turnId) return insertLegacyTopItem(item);

    let turnBlock = turnById.get(turnId);
    if (!turnBlock) {
      const body = h("div", { class: "turn-body", "data-testid": "turn-body" });
      const node = h("div", { class: "msg-wrap assistant turn-response", "data-testid": "turn-response", "data-turn-id": turnId }, body);
      const list = createBlockList(body, renderTurnSingle, seenMessages);
      turnBlock = { kind: "turn", turnId, items: [item], assistantItems: [], stopped: false, body, node, list, actionsNode: null, actionsText: "" };
      turnById.set(turnId, turnBlock);
      insertTopBlock(turnBlock, item);
    } else {
      turnBlock.items.push(item);
      turnBlock.items.sort(compareItems);
    }
    if (item.message && isAgentText(item.message)) {
      turnBlock.assistantItems.push(item);
    }
    if (item.message && isStoppedNotice(item.message)) {
      turnBlock.stopped = true;
    }
    const innerBlock = turnBlock.list.insertItem(item);
    return { list: turnBlock.list, block: innerBlock };
  }

  const append = (messages, entries) => {
    let changed = false;
    const fresh = [];

    for (const m of messages) {
      if (isRequestEvent(m)) continue;
      const existing = seenMessages.get(m.id);
      if (existing) {
        if (isTool(m)) {
          const nextCall = toolOf(m);
          const nextSig = callSignature(nextCall);
          if (nextSig !== existing.sig) {
            existing.item.call = nextCall;
            existing.sig = nextSig;
            if (existing.list) existing.list.updateToolBlock(existing.block);
            else syncToolRows(existing.block.node, existing.block.items.map((x) => x.call));
            changed = true;
          }
        }
        continue;
      }
      const call = isTool(m) ? toolOf(m) : null;
      if (call && isHiddenToolCall(call)) continue;
      fresh.push({ at: m.created_at, rank: rankOf(m), id: m.id, call, message: m });
    }

    const asked = [];
    for (const e of entries) {
      if (seenRequests.has(e.request.id)) continue;
      seenRequests.add(e.request.id);
      asked.push({ at: e.at, rank: 1, id: e.request.id, entry: e });
    }

    if (!fresh.length && !asked.length) {
      syncAllTurnActions();
      syncTrailingSpin();
      return changed;
    }

    const all = [...fresh, ...asked];
    all.sort(compareItems);

    const bubbleElOf = (node) => (node?.matches?.(".msg.user") ? node : node?.querySelector?.(".msg.user") || null);
    const attachContextToBlock = (block, instItem) => {
      if (!block.contexts) block.contexts = [];
      if (!block.contexts.some((x) => x.id === instItem.id)) {
        block.contexts.push(instItem);
        block.contexts.sort(compareItems);
      }
      syncBubbleContexts(block.bubbleEl, block.contexts.map((x) => x.message));
    };

    const batchUserKeys = new Set();
    for (const item of all) {
      if (item.message && isUserText(item.message)) {
        const key = userGroupKey(item.message);
        if (key) batchUserKeys.add(key);
      }
    }
    const batchContexts = new Map();

    for (const item of all) {
      if (item.message && isInstruction(item.message)) {
        const key = userGroupKey(item.message);
        if (key && batchUserKeys.has(key)) {
          if (!batchContexts.has(key)) batchContexts.set(key, []);
          batchContexts.get(key).push(item);
          continue;
        }
        if (key && userBlocksByKey.has(key)) {
          const targetBlock = userBlocksByKey.get(key);
          attachContextToBlock(targetBlock, item);
          seenMessages.set(item.message.id, { list: null, block: targetBlock, item, sig: "" });
          changed = true;
          continue;
        }
        if (key && orphanBlocksByKey.has(key)) {
          const orphanBlock = orphanBlocksByKey.get(key);
          attachContextToBlock(orphanBlock, item);
          seenMessages.set(item.message.id, { list: null, block: orphanBlock, item, sig: "" });
          changed = true;
          continue;
        }
        const placed = insertItem(item);
        placed.block.contexts = [item];
        placed.block.bubbleEl = bubbleElOf(placed.block.node);
        if (key) orphanBlocksByKey.set(key, placed.block);
        seenMessages.set(item.message.id, { list: placed.list, block: placed.block, item, sig: "" });
        changed = true;
        continue;
      }

      if (item.message && isUserText(item.message)) {
        const key = userGroupKey(item.message);
        let merged = [];
        if (key && orphanBlocksByKey.has(key)) {
          const orphan = orphanBlocksByKey.get(key);
          orphanBlocksByKey.delete(key);
          const idx = topBlocks.indexOf(orphan);
          if (idx !== -1) topBlocks.splice(idx, 1);
          orphan.node.remove();
          merged.push(...(orphan.contexts || []));
        }
        if (key && batchContexts.has(key)) {
          merged.push(...batchContexts.get(key));
          batchContexts.delete(key);
        }
        merged.sort(compareItems);
        item.contexts = merged;
        const placed = insertItem(item);
        placed.block.contexts = merged;
        placed.block.bubbleEl = bubbleElOf(placed.block.node);
        if (key) userBlocksByKey.set(key, placed.block);
        seenMessages.set(item.message.id, { list: placed.list, block: placed.block, item, sig: "" });
        for (const ctx of merged) {
          seenMessages.set(ctx.message.id, { list: null, block: placed.block, item: ctx, sig: "" });
        }
        changed = true;
        continue;
      }

      const placed = insertItem(item);
      if (item.message) {
        seenMessages.set(item.message.id, { list: placed.list, block: placed.block, item, sig: item.call ? callSignature(item.call) : "" });
      }
      changed = true;
    }
    syncAllTurnActions();
    syncTrailingSpin();
    return changed;
  };

  const activeTurnBlock = () => (
    activeTurnId
      ? turnById.get(activeTurnId)
      : (isRunning && topBlocks[topBlocks.length - 1]?.kind === "turn" ? topBlocks[topBlocks.length - 1] : null)
  );

  const syncTrailingSpin = () => {
    const nextList = turnSpinning ? (activeTurnBlock()?.list ?? null) : null;
    if (spinningList && spinningList !== nextList) {
      spinningList.setTrailingActive(false);
      spinningList = null;
    }
    if (!nextList) return false;
    const active = nextList.setTrailingActive(true);
    spinningList = active ? nextList : null;
    return active;
  };

  // Tell the thread which turn is currently running so action bars stay hidden until the turn ends,
  // and keep the trailing tool group spinning as "Using tools" until assistant text arrives or the turn stops.
  append.setTurnState = ({ activeTurnId: nextTurnId = null, isRunning: nextRunning = false, isSpinning = false } = {}) => {
    const turnChanged = activeTurnId !== nextTurnId || isRunning !== Boolean(nextRunning);
    activeTurnId = nextTurnId;
    isRunning = Boolean(nextRunning);
    turnSpinning = Boolean(isSpinning);
    if (turnChanged) syncAllTurnActions();
    syncTrailingSpin();
  };

  append.hasActiveToolGroup = () => Boolean(spinningList || attachedLiveList);

  // Merge live running tools into the active turn's trailing tool group when there is no intervening text.
  // Returns true if absorbed into the thread; false if the caller should render them separately.
  append.setLiveTools = (calls) => {
    const list = calls || [];
    const targetList = activeTurnBlock()?.list ?? null;
    if (attachedLiveList && attachedLiveList !== targetList) {
      attachedLiveList.detachLive();
      attachedLiveList = null;
    }
    if (!list.length || !targetList) {
      if (attachedLiveList) {
        attachedLiveList.detachLive();
        attachedLiveList = null;
      }
      return false;
    }
    const absorbed = targetList.setLiveTools(list);
    attachedLiveList = absorbed ? targetList : null;
    return absorbed;
  };

  return append;
}
