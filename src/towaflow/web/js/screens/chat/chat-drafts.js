// Per-chat browser draft persistence (`localStorage`) for New Chat and Existing Chats.
// Existing-chat drafts are cleared on send, when emptied, on chat delete, or by GC (30 days / max 50 entries).

export const MAX_INSTRUCTION_ROWS = 3;
const NEW_CHAT_PREFIX = "towaflow.newChat.";
const CHAT_DRAFT_PREFIX = "towaflow.chatDraft.";
const DRAFT_MAX_AGE_MS = 30 * 24 * 60 * 60 * 1000;
const DRAFT_MAX_COUNT = 50;

export const isInstructionRowSet = (row) => Boolean(row && (row.title || (typeof row.content === "string" && row.content.trim())));

/**
 * Normalize a persisted instruction row array into 0..3 set row objects.
 * @param {any} raw
 */
export function normalizeInstructionRows(raw) {
  if (!Array.isArray(raw) || !raw.length) return [];
  const rows = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = {
      title: typeof item.title === "string" ? item.title : "",
      content: typeof item.content === "string" ? item.content : null,
      knowledgeId: typeof item.knowledgeId === "number" ? item.knowledgeId : null,
    };
    if (!isInstructionRowSet(row)) continue;
    rows.push(row);
    if (rows.length >= MAX_INSTRUCTION_ROWS) break;
  }
  return rows;
}

const newChatKey = (ws) => `${NEW_CHAT_PREFIX}${ws}`;
const chatDraftKey = (ws, chatNumber) => `${CHAT_DRAFT_PREFIX}${ws}.${chatNumber}`;

export function readNewChatPrefs(ws) {
  try {
    const raw = localStorage.getItem(newChatKey(ws));
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

export function writeNewChatPrefs(ws, {
  text = "",
  presetId = null,
  agentToolName = "",
  agentConfigName = "",
  instructions = [],
} = {}) {
  try {
    localStorage.setItem(
      newChatKey(ws),
      JSON.stringify({
        text: String(text || ""),
        presetId: typeof presetId === "number" ? presetId : null,
        agentToolName: String(agentToolName || ""),
        agentConfigName: String(agentConfigName || ""),
        instructions: normalizeInstructionRows(instructions),
        updatedAt: Date.now(),
      }),
    );
  } catch (_) {
    /* storage unavailable */
  }
}

export function readChatDraft(ws, chatNumber) {
  try {
    const raw = localStorage.getItem(chatDraftKey(ws, chatNumber));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    if (typeof parsed.updatedAt === "number" && Date.now() - parsed.updatedAt > DRAFT_MAX_AGE_MS) {
      localStorage.removeItem(chatDraftKey(ws, chatNumber));
      return null;
    }
    return parsed;
  } catch (_) {
    return null;
  }
}

export function writeChatDraft(ws, chatNumber, { text = "", instructions = [] }) {
  const hasText = Boolean(String(text || "").trim());
  const rows = normalizeInstructionRows(instructions);
  if (!hasText && !rows.length) {
    clearChatDraft(ws, chatNumber);
    return;
  }
  try {
    localStorage.setItem(
      chatDraftKey(ws, chatNumber),
      JSON.stringify({ text: String(text || ""), instructions: rows, updatedAt: Date.now() }),
    );
  } catch (_) {
    /* storage unavailable */
  }
}

export function clearChatDraft(ws, chatNumber) {
  if (!ws || chatNumber === undefined || chatNumber === null) return;
  try {
    localStorage.removeItem(chatDraftKey(ws, chatNumber));
  } catch (_) {
    /* storage unavailable */
  }
}

export function pruneChatDrafts(now = Date.now()) {
  try {
    const entries = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (!key || !key.startsWith(CHAT_DRAFT_PREFIX)) continue;
      let updatedAt = 0;
      let valid = false;
      try {
        const parsed = JSON.parse(localStorage.getItem(key) || "");
        if (parsed && typeof parsed === "object") {
          updatedAt = typeof parsed.updatedAt === "number" ? parsed.updatedAt : 0;
          valid = true;
        }
      } catch (_) {
        valid = false;
      }
      if (!valid || !updatedAt || now - updatedAt > DRAFT_MAX_AGE_MS) {
        entries.push({ key, updatedAt, expire: true });
      } else {
        entries.push({ key, updatedAt, expire: false });
      }
    }
    for (const item of entries) {
      if (item.expire) localStorage.removeItem(item.key);
    }
    const kept = entries.filter((item) => !item.expire).sort((a, b) => b.updatedAt - a.updatedAt);
    for (const extra of kept.slice(DRAFT_MAX_COUNT)) {
      localStorage.removeItem(extra.key);
    }
  } catch (_) {
    /* storage unavailable */
  }
}
