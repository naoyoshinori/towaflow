// Unit tests for chat draft and new-chat preference persistence in screens/chat/chat-drafts.js.

import test, { afterEach, beforeEach } from "node:test";
import assert from "node:assert/strict";

import {
  MAX_INSTRUCTION_ROWS,
  clearChatDraft,
  isInstructionRowSet,
  normalizeInstructionRows,
  pruneChatDrafts,
  readChatDraft,
  readNewChatPrefs,
  writeChatDraft,
  writeNewChatPrefs,
} from "../../src/towaflow/web/js/screens/chat/chat-drafts.js";

const originalLocalStorageDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");

function createMemoryStorage() {
  /** @type {Map<string, string>} */
  const store = new Map();
  return {
    get length() {
      return store.size;
    },
    key(index) {
      return [...store.keys()][index] ?? null;
    },
    getItem(key) {
      return store.has(key) ? store.get(key) : null;
    },
    setItem(key, value) {
      store.set(String(key), String(value));
    },
    removeItem(key) {
      store.delete(String(key));
    },
    clear() {
      store.clear();
    },
  };
}

beforeEach(() => {
  Object.defineProperty(globalThis, "localStorage", {
    value: createMemoryStorage(),
    configurable: true,
    writable: true,
  });
});

afterEach(() => {
  if (originalLocalStorageDesc) {
    Object.defineProperty(globalThis, "localStorage", originalLocalStorageDesc);
  } else {
    delete globalThis.localStorage;
  }
});

test("isInstructionRowSet and normalizeInstructionRows filter empty rows and cap at MAX_INSTRUCTION_ROWS", () => {
  assert.equal(isInstructionRowSet(null), false);
  assert.equal(isInstructionRowSet({ title: "", content: "   " }), false);
  assert.equal(isInstructionRowSet({ title: "Style", content: null }), true);
  assert.equal(isInstructionRowSet({ title: "", content: "Be concise" }), true);

  assert.deepEqual(normalizeInstructionRows(null), []);
  assert.deepEqual(normalizeInstructionRows([]), []);

  const rows = normalizeInstructionRows([
    null,
    "invalid",
    { title: "", content: "   ", knowledgeId: 1 },
    { title: "One", content: null, knowledgeId: 10 },
    { title: "", content: "Two", knowledgeId: "not-a-number" },
    { title: "Three", content: "Body", knowledgeId: 30 },
    { title: "Four", content: "Overflow", knowledgeId: 40 },
  ]);

  assert.equal(rows.length, MAX_INSTRUCTION_ROWS);
  assert.deepEqual(rows, [
    { title: "One", content: null, knowledgeId: 10 },
    { title: "", content: "Two", knowledgeId: null },
    { title: "Three", content: "Body", knowledgeId: 30 },
  ]);
});

test("readNewChatPrefs and writeNewChatPrefs round-trip and tolerate corrupted JSON", () => {
  assert.equal(readNewChatPrefs("demo"), null);

  writeNewChatPrefs("demo", {
    text: "Hello",
    presetId: 7,
    agentToolName: "codex",
    agentConfigName: "fast",
    instructions: [
      { title: "Rule", content: "Use strict types", knowledgeId: 2 },
      { title: "", content: "   ", knowledgeId: null },
    ],
  });

  const saved = readNewChatPrefs("demo");
  assert.equal(saved.text, "Hello");
  assert.equal(saved.presetId, 7);
  assert.equal(saved.agentToolName, "codex");
  assert.equal(saved.agentConfigName, "fast");
  assert.deepEqual(saved.instructions, [{ title: "Rule", content: "Use strict types", knowledgeId: 2 }]);
  assert.equal(typeof saved.updatedAt, "number");

  globalThis.localStorage.setItem("towaflow.newChat.demo", "{broken");
  assert.equal(readNewChatPrefs("demo"), null);
});

test("chat drafts round-trip, clear when emptied, and expire after 30 days on read", () => {
  writeChatDraft("demo", 12, {
    text: "Work in progress",
    instructions: [{ title: "Note", content: "Check edge cases", knowledgeId: null }],
  });

  const loaded = readChatDraft("demo", 12);
  assert.equal(loaded.text, "Work in progress");
  assert.equal(loaded.instructions.length, 1);

  // Writing whitespace-only text with no valid instructions removes the draft key.
  writeChatDraft("demo", 12, { text: "   ", instructions: [{ title: "", content: "  " }] });
  assert.equal(readChatDraft("demo", 12), null);
  assert.equal(globalThis.localStorage.getItem("towaflow.chatDraft.demo.12"), null);

  // An expired draft (>30 days old) returns null and is removed on read.
  const staleAt = Date.now() - 31 * 24 * 60 * 60 * 1000;
  globalThis.localStorage.setItem(
    "towaflow.chatDraft.demo.99",
    JSON.stringify({ text: "old", instructions: [], updatedAt: staleAt }),
  );
  assert.equal(readChatDraft("demo", 99), null);
  assert.equal(globalThis.localStorage.getItem("towaflow.chatDraft.demo.99"), null);

  // clearChatDraft ignores missing workspace or chat number without throwing.
  clearChatDraft("", 1);
  clearChatDraft("demo", null);
  clearChatDraft("demo", undefined);
});

test("pruneChatDrafts removes expired/corrupted drafts, preserves unrelated keys, and enforces LRU cap of 50", () => {
  const now = 1_800_000_000_000;
  const dayMs = 24 * 60 * 60 * 1000;

  globalThis.localStorage.setItem("unrelated.key", "keep");
  globalThis.localStorage.setItem("towaflow.newChat.demo", JSON.stringify({ text: "keep" }));
  globalThis.localStorage.setItem("towaflow.chatDraft.demo.broken", "{not-json");
  globalThis.localStorage.setItem("towaflow.chatDraft.demo.notimestamp", JSON.stringify({ text: "no ts" }));
  globalThis.localStorage.setItem(
    "towaflow.chatDraft.demo.expired",
    JSON.stringify({ text: "stale", updatedAt: now - 31 * dayMs }),
  );

  // Insert 55 valid drafts with increasing updatedAt (chat 1 oldest .. chat 55 newest).
  for (let i = 1; i <= 55; i++) {
    globalThis.localStorage.setItem(
      `towaflow.chatDraft.demo.${i}`,
      JSON.stringify({ text: `msg-${i}`, updatedAt: now - (60 - i) * 1000 }),
    );
  }

  pruneChatDrafts(now);

  assert.equal(globalThis.localStorage.getItem("unrelated.key"), "keep");
  assert.notEqual(globalThis.localStorage.getItem("towaflow.newChat.demo"), null);
  assert.equal(globalThis.localStorage.getItem("towaflow.chatDraft.demo.broken"), null);
  assert.equal(globalThis.localStorage.getItem("towaflow.chatDraft.demo.notimestamp"), null);
  assert.equal(globalThis.localStorage.getItem("towaflow.chatDraft.demo.expired"), null);

  // Oldest 5 (1..5) are evicted; newest 50 (6..55) remain.
  for (let i = 1; i <= 5; i++) {
    assert.equal(globalThis.localStorage.getItem(`towaflow.chatDraft.demo.${i}`), null);
  }
  for (let i = 6; i <= 55; i++) {
    assert.notEqual(globalThis.localStorage.getItem(`towaflow.chatDraft.demo.${i}`), null);
  }
});
