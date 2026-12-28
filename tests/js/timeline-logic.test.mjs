// Pure unit tests for src/towaflow/web/js/screens/chat/timeline-logic.js.

import test from "node:test";
import assert from "node:assert/strict";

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
} from "../../src/towaflow/web/js/screens/chat/timeline-logic.js";

test("toolOf prefers object payload, falls back to JSON content/text, and survives malformed JSON", () => {
  assert.deepEqual(
    toolOf({ payload: { call_id: "c1", tool: "read_file", status: "running" }, content: '{"tool":"ignored"}' }),
    { call_id: "c1", tool: "read_file", status: "running" },
  );
  assert.deepEqual(
    toolOf({ payload: { title: "List" } }),
    { tool: "tool", status: "ended", title: "List" },
  );
  assert.deepEqual(
    toolOf({ content: '{"call_id":"c2","tool":"bash","status":"completed"}' }),
    { call_id: "c2", tool: "bash", status: "completed" },
  );
  assert.deepEqual(
    toolOf({ text: '{"tool":"grep"}' }),
    { tool: "grep", status: "ended" },
  );
  assert.deepEqual(
    toolOf({ content: "not valid json" }),
    { tool: "tool", status: "ended" },
  );
});

test("message kind and role predicates separate user text, instructions, followups, tools, and agent text", () => {
  const userMsg = { role: "user", kind: "text" };
  const instructionMsg = { role: "user", kind: "instruction" };
  const followupMsg = { role: "user", kind: "auto_followup" };
  const toolByKind = { role: "assistant", kind: "tool_call" };
  const toolByRole = { role: "tool", kind: "text" };
  const reqEvent = { role: "user", kind: "request_event" };
  const assistantMsg = { role: "assistant", kind: "text" };
  const agentMsg = { role: "agent", kind: "text" };

  assert.equal(isUserText(userMsg), true);
  assert.equal(isUserText(instructionMsg), false);
  assert.equal(isUserText(followupMsg), false);
  assert.equal(isUserText(reqEvent), false);
  assert.equal(isUserText(toolByRole), false);

  assert.equal(isInstruction(instructionMsg), true);
  assert.equal(isAutoFollowup(followupMsg), true);
  assert.equal(isRequestEvent(reqEvent), true);

  assert.equal(isTool(toolByKind), true);
  assert.equal(isTool(toolByRole), true);
  assert.equal(isAgentText(assistantMsg), true);
  assert.equal(isAgentText(agentMsg), true);
  assert.equal(isAgentText(toolByKind), false);
});

test("lastSaid skips trailing tool calls and request events without mutating input array", () => {
  const messages = [
    { id: 1, role: "user", kind: "text", content: "hi" },
    { id: 2, role: "assistant", kind: "text", content: "answer" },
    { id: 3, role: "tool", kind: "tool_call", content: "{}" },
    { id: 4, role: "system", kind: "request_event", content: "{}" },
  ];
  const snapshot = [...messages];
  assert.equal(lastSaid(messages)?.id, 2);
  assert.deepEqual(messages, snapshot);
  assert.equal(lastSaid([{ id: 3, role: "tool", kind: "tool_call" }]), undefined);
});

test("rankOf and compareItems order same-timestamp items deterministically", () => {
  assert.equal(rankOf({ kind: "instruction", role: "user" }), -1);
  assert.equal(rankOf({ kind: "text", role: "user" }), 0);
  assert.equal(rankOf({ kind: "tool_call", role: "tool" }), 1);
  assert.equal(rankOf({ kind: "text", role: "assistant" }), 2);
  assert.equal(rankOf({ kind: "auto_followup", role: "user" }), 2);

  const items = [
    { at: "2026-01-01T00:00:02Z", rank: 0, id: 1 },
    { at: "2026-01-01T00:00:01Z", rank: 2, id: 5 },
    { at: "2026-01-01T00:00:01Z", rank: 2, id: 4 },
    { at: "2026-01-01T00:00:01Z", rank: 0, id: 3 },
    { at: "2026-01-01T00:00:01Z", rank: -1, id: 9 },
    { at: "2026-01-01T00:00:01Z", rank: 1, id: 2 },
  ];
  items.sort(compareItems);
  assert.deepEqual(
    items.map((x) => [x.at, x.rank, x.id]),
    [
      ["2026-01-01T00:00:01Z", -1, 9],
      ["2026-01-01T00:00:01Z", 0, 3],
      ["2026-01-01T00:00:01Z", 1, 2],
      ["2026-01-01T00:00:01Z", 2, 4],
      ["2026-01-01T00:00:01Z", 2, 5],
      ["2026-01-01T00:00:02Z", 0, 1],
    ],
  );
});

test("callSignature reflects changes in status, tool, title, input, and output", () => {
  const base = { status: "running", tool: "bash", title: "ls", input: "ls -la", output: "" };
  const sig = callSignature(base);
  assert.notEqual(sig, callSignature({ ...base, status: "completed" }));
  assert.notEqual(sig, callSignature({ ...base, output: "file.txt" }));
  assert.equal(callSignature({}), "||||");
});
