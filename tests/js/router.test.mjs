// Unit tests for hash routing, URL builders, and tab switcher helpers in core/router.js.

import test from "node:test";
import assert from "node:assert/strict";

import * as router from "../../src/towaflow/web/js/core/router.js";

test("parseHash decodes segments, parses query params, and survives malformed percent-encoding", () => {
  const parsed = router.parseHash("#/w/my%20ws/chat/12?tab=log&q=hello%20world");
  assert.equal(parsed.raw, "w/my%20ws/chat/12?tab=log&q=hello%20world");
  assert.equal(parsed.path, "w/my%20ws/chat/12");
  assert.deepEqual(parsed.parts, ["w", "my ws", "chat", "12"]);
  assert.equal(parsed.query.get("tab"), "log");
  assert.equal(parsed.query.get("q"), "hello world");

  // Malformed percent-encoding falls back to the raw segment instead of throwing URIError.
  const malformed = router.parseHash("#/w/%E0%A4%A/tasks/5");
  assert.deepEqual(malformed.parts, ["w", "%E0%A4%A", "tasks", "5"]);

  const empty = router.parseHash("");
  assert.equal(empty.path, "");
  assert.deepEqual(empty.parts, [""]);
  assert.equal([...empty.query.keys()].length, 0);
});

test("route builders encode segments consistently", () => {
  assert.equal(router.workspaceRoute("a/b", "tasks"), "#/w/a%2Fb/tasks");
  assert.equal(router.workspaceRoute("a/b", "chat", 9), "#/w/a%2Fb/chat/9");
  assert.equal(router.subRoute("#/w/demo/tasks", undefined), "#/w/demo/tasks");
  assert.equal(router.subRoute("#/w/demo/tasks", null), "#/w/demo/tasks");
  assert.equal(router.subRoute("#/w/demo/tasks", "t 1"), "#/w/demo/tasks/t%201");

  assert.equal(router.historyJobRoute("demo", 42), "#/w/demo/history/42/task");
  assert.equal(router.historyJobRoute("demo", 42, "log"), "#/w/demo/history/42/log");
  assert.equal(router.queueJobRoute("demo", 2, 15), "#/w/demo/queue/2/job/15/chat");
  assert.equal(router.queueJobRoute("demo", 2, 15, "task"), "#/w/demo/queue/2/job/15/task");

  assert.equal(router.agentsRoute("tools"), "#/agents/tools");
  assert.equal(router.agentsRoute("tools", "my agent"), "#/agents/tools/my%20agent");
  assert.equal(router.systemSettingsRoute("tokens", 3), "#/settings/tokens/3");
  assert.equal(router.knowledgeRoute(), "#/knowledge");
  assert.equal(router.knowledgeRoute("notes"), "#/knowledge?type=note");
});

test("parseJobDetailRoute normalizes history and queue routes and rejects non-matching paths", () => {
  const histValid = router.parseJobDetailRoute(["w", "demo", "history", "7", "log"]);
  assert.deepEqual(histValid, {
    source: "history",
    workspace: "demo",
    jobNumber: "7",
    queueNumber: null,
    tab: "log",
    defaultTab: "task",
    needsNormalize: false,
    canonicalHash: "#/w/demo/history/7/log",
    returnRoute: "#/w/demo/history",
    key: "demo|history||7",
  });

  const histDefault = router.parseJobDetailRoute(["w", "demo", "history", "7"]);
  assert.equal(histDefault?.tab, "task");
  assert.equal(histDefault?.needsNormalize, true);
  assert.equal(histDefault?.canonicalHash, "#/w/demo/history/7/task");

  const histInvalidTab = router.parseJobDetailRoute(["w", "demo", "history", "7", "bogus"]);
  assert.equal(histInvalidTab?.tab, "task");
  assert.equal(histInvalidTab?.needsNormalize, true);

  const histExtra = router.parseJobDetailRoute(["w", "demo", "history", "7", "chat", "extra"]);
  assert.equal(histExtra?.tab, "chat");
  assert.equal(histExtra?.needsNormalize, true);

  const queueValid = router.parseJobDetailRoute(["w", "demo", "queue", "3", "job", "9", "chat"]);
  assert.deepEqual(queueValid, {
    source: "queue",
    workspace: "demo",
    jobNumber: "9",
    queueNumber: "3",
    tab: "chat",
    defaultTab: "chat",
    needsNormalize: false,
    canonicalHash: "#/w/demo/queue/3/job/9/chat",
    returnRoute: "#/w/demo/queue/3",
    key: "demo|queue|3|9",
  });

  const queueMissingTab = router.parseJobDetailRoute(["w", "demo", "queue", "3", "job", "9"]);
  assert.equal(queueMissingTab?.tab, "chat");
  assert.equal(queueMissingTab?.needsNormalize, true);

  const queueExtra = router.parseJobDetailRoute(["w", "demo", "queue", "3", "job", "9", "log", "extra"]);
  assert.equal(queueExtra?.tab, "log");
  assert.equal(queueExtra?.needsNormalize, true);

  assert.equal(router.parseJobDetailRoute(["w", "", "history", "7"]), null);
  assert.equal(router.parseJobDetailRoute(["w", "demo", "queue", "3", "other", "9"]), null);
  assert.equal(router.parseJobDetailRoute(["settings", "general"]), null);
});

test("registerTabSwitcher dispatches matching keys and ignores stale cleanup", () => {
  /** @type {string[]} */
  const calls = [];
  const unregisterFirst = router.registerTabSwitcher("demo|history||1", (tab) => calls.push(`first:${tab}`));

  assert.equal(router.trySwitchActiveTab("demo|history||2", "log"), false);
  assert.equal(router.trySwitchActiveTab("demo|history||1", "log"), true);
  assert.deepEqual(calls, ["first:log"]);

  // A newer registration supersedes the previous one; stale cleanup must not clear the newer entry.
  const unregisterSecond = router.registerTabSwitcher("demo|history||2", (tab) => calls.push(`second:${tab}`));
  unregisterFirst();
  assert.equal(router.trySwitchActiveTab("demo|history||2", "chat"), true);
  assert.deepEqual(calls, ["first:log", "second:chat"]);

  unregisterSecond();
  assert.equal(router.trySwitchActiveTab("demo|history||2", "task"), false);
});

test("hash predicates classify chat and settings routes", () => {
  assert.equal(router.chatNumberFromHash("#/w/demo/chat/42"), "42");
  assert.equal(router.chatNumberFromHash("#/w/demo/chat"), "");
  assert.equal(router.chatNumberFromHash("#/w/demo/tasks/42"), "");

  assert.equal(router.isNewChatHash("#/w/demo/chat"), true);
  assert.equal(router.isNewChatHash("#/w/demo/chat/42"), false);
  assert.equal(router.isNewChatHash("#/w/demo/tasks"), false);

  assert.equal(router.isSettingsHash("#/settings/tokens"), true);
  assert.equal(router.isSettingsHash("#/w/demo/settings/general"), true);
  assert.equal(router.isSettingsHash("#/w/demo/tasks"), false);

});
