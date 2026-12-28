// Pure Web UI logic unit tests (format, state, notifications, permissions, tool-log)
// executed natively via node --test.

import test from "node:test";
import assert from "node:assert/strict";

import * as formatLogic from "../../src/towaflow/web/js/core/format.js";
import * as stateLogic from "../../src/towaflow/web/js/core/state-logic.js";
import * as notificationsLogic from "../../src/towaflow/web/js/shell/notifications-logic.js";
import * as permissionsLogic from "../../src/towaflow/web/js/screens/chat/permissions-logic.js";
import * as toolLogLogic from "../../src/towaflow/web/js/screens/chat/tool-log-logic.js";

test("when, tokenState, and ago boundaries", () => {
  const now = 1_795_000_000_000; // 2026-11-18T11:06:40.000Z
  const iso = (delta) => new Date(now + delta).toISOString();

  const sample = new Date(2026, 10, 18, 9, 30, 45);
  assert.equal(formatLogic.when(sample.toISOString()), "2026-11-18 09:30");
  assert.equal(formatLogic.when("not-a-date"), "—");
  assert.equal(formatLogic.when(null), "—");
  assert.equal(
    formatLogic.tokenState({ revoked_at: "2026-11-18T09:00:00Z", expires_at: "2099-01-01T00:00:00Z" }, now),
    "revoked",
  );
  assert.equal(formatLogic.tokenState({ revoked_at: null, expires_at: iso(0) }, now), "expired");
  assert.equal(formatLogic.tokenState({ revoked_at: null, expires_at: iso(1000) }, now), "active");
  assert.equal(formatLogic.tokenState({ revoked_at: null, expires_at: null }, now), "active");
  assert.equal(formatLogic.ago(iso(5000), now), "just now");
  assert.equal(formatLogic.ago(iso(-59000), now), "just now");
  assert.equal(formatLogic.ago(iso(-60000), now), "1m ago");
  assert.equal(formatLogic.ago(iso(-7200000), now), "2h ago");
  assert.equal(formatLogic.ago(iso(-86400000), now), "1d ago");
  assert.equal(formatLogic.ago("bad", 0), "—");

  const refNow = new Date(2026, 10, 18, 15, 0, 0);
  assert.equal(formatLogic.formatEditedAt(new Date(2026, 10, 18, 9, 5, 0).toISOString(), refNow), "Edited 09:05");
  assert.equal(formatLogic.formatEditedAt(new Date(2026, 10, 17, 22, 10, 0).toISOString(), refNow), "Edited Yesterday");
  assert.equal(formatLogic.formatEditedAt(new Date(2026, 9, 3, 12, 0, 0).toISOString(), refNow), "Edited Oct 3");
  assert.equal(formatLogic.formatEditedAt(new Date(2025, 0, 15, 12, 0, 0).toISOString(), refNow), "Edited Jan 15, 2025");
  assert.equal(formatLogic.formatEditedAt(null, refNow), "");
  assert.equal(formatLogic.formatEditedAt("bad", refNow), "");
});

test("role and capability resolution and URL encoding", () => {
  const user = { role: "user", workspaces: ["alpha"] };
  const viewer = { role: "viewer", workspaces: ["*"] };
  const admin = { role: "admin", workspaces: ["*"] };

  assert.equal(stateLogic.roleInFor(null, "alpha"), null);
  assert.equal(stateLogic.roleInFor(user, "alpha"), "user");
  assert.equal(stateLogic.roleInFor(user, "beta"), null);
  assert.equal(stateLogic.roleInFor(viewer, "other"), "viewer");
  assert.equal(stateLogic.roleInFor(admin, "anything"), "admin");

  assert.equal(stateLogic.canFor(user, "user", "alpha"), true);
  assert.equal(stateLogic.canFor(user, "user", "beta"), false);
  assert.equal(stateLogic.canFor(user, "user", null), true);
  assert.equal(stateLogic.canFor(user, "admin", null), false);
  assert.equal(stateLogic.canFor(admin, "admin", null), true);
  assert.equal(stateLogic.canFor(viewer, "user", "alpha"), false);

  assert.equal(stateLogic.pickWorkspaceName([{ name: "default" }, { name: "alpha" }], "alpha"), "alpha");
  assert.equal(stateLogic.pickWorkspaceName([{ name: "first" }, { name: "default" }], "missing"), "default");
  assert.equal(stateLogic.pickWorkspaceName([{ name: "first" }, { name: "second" }], null), "first");
  assert.equal(stateLogic.pickWorkspaceName([], "alpha"), null);

  assert.equal(stateLogic.inWorkspace("a b/c", "tasks", 7, "/jobs"), "/workspaces/a%20b%2Fc/tasks/7/jobs");
  assert.equal(stateLogic.workspaceUrlFor("demo", "chat", 3), "#/w/demo/chat/3");
  assert.equal(stateLogic.workspaceUrlFor("demo", "tasks", null), "#/w/demo/tasks");
});

test("notification visibility, workspace filtering, dismiss, popups, ordering, and stop status", () => {
  const cfg = "configuration_issue";
  const wait = "job_user_input_required";
  const items = [
    { id: 1, kind: cfg, severity: "warning", created_at: "2026-11-18T10:01:00Z", source: { type: "queue", workspace_name: "demo", queue_number: 1, issue: "queue_preset_no_agent" } },
    { id: 2, kind: cfg, severity: "warning", created_at: "2026-11-18T10:02:00Z", source: { type: "workspace", workspace_name: "demo", issue: "no_work_directory" } },
    { id: 3, kind: cfg, severity: "warning", created_at: "2026-11-18T10:03:00Z", source: { type: "system", issue: "no_agent_registered" } },
    { id: 4, kind: wait, severity: "action", created_at: "2026-11-18T10:04:00Z", source: { type: "job", workspace_name: "demo", job_number: 5, queue_number: 1 } },
    { id: 5, kind: wait, severity: "action", created_at: "2026-11-18T10:05:00Z", source: { type: "job", workspace_name: "other", job_number: 6, queue_number: 1 } },
    { id: 6, kind: "job_failed", severity: "error", dismiss_policy: "user", created_at: "2026-11-18T10:06:00Z", source: { type: "job", workspace_name: "demo", job_number: 9 } },
    { id: 7, kind: "future_kind", source: {} },
  ];
  const meta = {
    workspaceQueues: [{ number: 1, name: "Main" }],
  };

  assert.equal(notificationsLogic.visibleToMode(items[0], false), false);
  assert.equal(notificationsLogic.visibleToMode(items[0], true), true);
  assert.equal(notificationsLogic.visibleToMode(items[1], false), true);

  assert.deepEqual(
    notificationsLogic.filterNotifications(items, { workspace: "demo", automationEnabled: true }).map((n) => n.id),
    [1, 2, 3, 4, 6, 7],
  );
  assert.deepEqual(
    notificationsLogic.filterNotifications(items, { workspace: "demo", automationEnabled: false }).map((n) => n.id),
    [2, 3, 4, 6, 7],
  );
  assert.deepEqual(
    notificationsLogic.filterNotifications(items, { workspace: "other", automationEnabled: true }).map((n) => n.id),
    [3, 5, 7],
  );

  assert.equal(
    notificationsLogic.mayDismissNotification(items[3], (need, ws) => need === "user" && ws === "demo"),
    true,
  );
  assert.equal(notificationsLogic.mayDismissNotification(items[3], () => false), false);
  assert.equal(notificationsLogic.mayDismissNotification(items[2], (need) => need === "admin"), true);

  assert.deepEqual(notificationsLogic.describeNotification(items[6]), {
    text: "future_kind",
    href: null,
  });
  assert.deepEqual(notificationsLogic.describeNotification(items[5], meta), {
    text: "Job #9 failed",
    href: "#/w/demo/history/9",
  });

  assert.deepEqual(
    notificationsLogic
      .selectPopupNotices(items, { closedIds: new Set([2]), workspace: "demo", ...meta })
      .map((n) => n.key),
    ["n:1", "n:3", "n:4"],
  );

  assert.deepEqual(notificationsLogic.pruneTrackedIds([1, 2, 3], new Set([2, 4])), {
    remaining: [2],
    changed: true,
  });
  assert.deepEqual(
    notificationsLogic
      .sortPopups([
        { key: "older", tone: "state", createdAt: 1000 },
        { key: "newest", tone: "temp", createdAt: 3000 },
        { key: "server", tone: "server", createdAt: 500 },
        { key: "middle", tone: "state", createdAt: 2000 },
      ])
      .map((e) => e.key),
    ["server", "newest", "middle", "older"],
  );

  let got = null;
  notificationsLogic
    .describeNotification(items[0], {
      ...meta,
      onOpenIssue: (ws, issue, src) => {
        got = { ws, hash: issue.hash, q: src.queue_number };
      },
    })
    .open();
  assert.deepEqual(got, { ws: "demo", hash: "#/agents/presets", q: 1 });
  assert.equal(notificationsLogic.notificationTargetPrefix(items[0]), "#/agents/presets");

  assert.deepEqual(
    {
      ws: notificationsLogic.ISSUES.no_active_workspace.item,
      q: notificationsLogic.ISSUES.no_queue.item,
      agent: notificationsLogic.ISSUES.no_agent_registered.hash,
    },
    { ws: "new", q: "new", agent: "#/agents/tools/new" },
  );
});

test("command extraction, notes dedupe, and request splitting", () => {
  const pCmd = {
    permission: "execute",
    patterns: ["npm test"],
    metadata: { input: { command: "npm test" }, details: "Run tests" },
  };
  const pPat = { permission: "edit", patterns: ["a.py", "b.py"], metadata: { title: "Edit files" } };
  const pTargets = {
    permission: "execute",
    patterns: ["src/a.py", "src/b.py"],
    metadata: { input: { CommandLine: "pytest" }, details: "Verify suite" },
  };

  assert.deepEqual(permissionsLogic.mainOf(pCmd), { text: "npm test", fromPatterns: false });
  assert.deepEqual(permissionsLogic.mainOf(pPat), { text: "a.py\nb.py", fromPatterns: true });
  assert.deepEqual(
    permissionsLogic.mainOf({ permission: "think", patterns: [], metadata: { title: "Plan changes" } }),
    { text: "Plan changes", fromPatterns: false },
  );
  assert.deepEqual(permissionsLogic.mainOf({ permission: "mcp" }), { text: "mcp", fromPatterns: false });

  const mainLong = permissionsLogic.mainOf({ permission: "execute", metadata: { input: { cmd: "x".repeat(2050) } } });
  assert.equal(mainLong.text.length, 2001);
  assert.equal(mainLong.text.endsWith("…"), true);

  assert.deepEqual(permissionsLogic.noteLinesOf(pCmd), ["Run tests"]);
  assert.deepEqual(permissionsLogic.noteLinesOf(pTargets), ["Verify suite", "Targets: src/a.py, src/b.py"]);
  assert.equal(permissionsLogic.shortValue("y".repeat(250)).length, 201);

  const split = permissionsLogic.splitRequests(
    [
      { id: 5, kind: "permission", state: "pending", created_at: "2026-11-18T10:00:00Z" },
      { id: 2, kind: "question", state: "delivery_failed", created_at: "2026-11-18T10:01:00Z" },
      { id: 3, kind: "question", state: "answered", created_at: "2026-11-18T10:05:00Z" },
      { id: 4, kind: "question", state: "answered", created_at: "2026-11-18T09:50:00Z" },
      { id: 6, kind: "permission", state: "cancelled", created_at: "2026-11-18T10:06:00Z" },
    ],
    "2026-11-18T10:02:00Z",
  );
  assert.deepEqual(
    split.open.map((r) => r.id),
    [2, 5],
  );
  assert.deepEqual(
    split.done.map((r) => r.id),
    [3],
  );
});

test("formatToolRequest and formatToolResponse unwrap common JSON", () => {
  assert.equal(toolLogLogic.formatToolRequest(JSON.stringify({ command: "pytest -q", cwd: "/repo" })), "pytest -q");
  assert.equal(toolLogLogic.formatToolRequest(JSON.stringify({ path: "src/app.py" })), "src/app.py");
  assert.equal(
    toolLogLogic.formatToolRequest(JSON.stringify({ path: "src/app.py", pattern: "TODO" })),
    "path: src/app.py\npattern: TODO",
  );
  assert.equal(toolLogLogic.formatToolRequest("ls -la"), "ls -la");
  assert.equal(
    toolLogLogic.formatToolResponse(JSON.stringify({ stdout: "line1\nline2", exitCode: 0 })),
    "line1\nline2",
  );
  assert.equal(
    toolLogLogic.formatToolResponse(JSON.stringify({ stdout: "out", stderr: "boom", exit_code: 2 })),
    "out\n\n[stderr]\nboom\n\nexit code: 2",
  );
  assert.equal(toolLogLogic.formatToolResponse("ok"), "ok");
});

test("chat_user_input_required notification description and workspace scoping", () => {
  const item = {
    id: 7,
    kind: "chat_user_input_required",
    severity: "action",
    dismiss_policy: "system",
    source: { type: "chat", workspace_name: "demo", chat_number: 3 },
  };
  const desc = notificationsLogic.describeNotification(item);
  assert.equal(desc.text, "Chat #3 is waiting for you");
  assert.equal(desc.href, "#/w/demo/chat/3");

  const popupInWorkspace = notificationsLogic.selectPopupNotices([item], { workspace: "demo" });
  assert.equal(popupInWorkspace.length, 1);
  assert.equal(popupInWorkspace[0].href, "#/w/demo/chat/3");
  assert.deepEqual(notificationsLogic.selectPopupNotices([item], { workspace: "other" }), []);
});

test("notifications filter other-workspace configuration issues and fall back to #number across workspaces", () => {
  const sameWsQueueIssue = {
    id: 10,
    kind: "configuration_issue",
    source: { type: "queue", workspace_name: "ws-a", queue_number: 1, issue: "queue_preset_no_agent" },
  };
  const otherWsQueueIssue = {
    id: 11,
    kind: "configuration_issue",
    source: { type: "queue", workspace_name: "ws-b", queue_number: 1, issue: "queue_preset_no_agent" },
  };
  const otherWsDirIssue = {
    id: 12,
    kind: "configuration_issue",
    source: { type: "workspace", workspace_name: "ws-b", issue: "no_work_directory" },
  };
  const systemIssue = {
    id: 13,
    kind: "configuration_issue",
    source: { type: "system", issue: "no_agent_registered" },
  };

  const popups = notificationsLogic.selectPopupNotices(
    [sameWsQueueIssue, otherWsQueueIssue, otherWsDirIssue, systemIssue],
    {
      workspace: "ws-a",
      workspaceQueues: [{ number: 1, name: "Alpha Main" }],
    },
  );
  assert.deepEqual(
    popups.map((p) => p.key),
    ["n:10", "n:13"],
  );
  assert.equal(popups[0].text, 'Queue "Alpha Main"\'s Agent Preset has no Agent Tool configured.');

  // Cross-workspace queue notifications must not reuse the current workspace's queue name.
  const otherQueueDesc = notificationsLogic.describeNotification(otherWsQueueIssue, {
    workspaceQueues: [{ number: 1, name: "Alpha Main" }],
    currentWorkspace: "ws-a",
  });
  assert.equal(otherQueueDesc.text, "Queue #1's Agent Preset has no Agent Tool configured.");
});

test("navigating to a notification's target hash closes its floating card in RAM", () => {
  const agentIssue = {
    id: 20,
    kind: "configuration_issue",
    source: { type: "system", issue: "no_agent_registered" },
  };
  const chatWait = {
    id: 21,
    kind: "chat_user_input_required",
    source: { type: "chat", workspace_name: "demo", chat_number: 3 },
  };
  const workDirIssue = {
    id: 22,
    kind: "configuration_issue",
    source: { type: "workspace", workspace_name: "demo", issue: "no_work_directory" },
  };

  assert.equal(notificationsLogic.notificationTargetPrefix(agentIssue), "#/agents/tools");
  assert.equal(notificationsLogic.notificationTargetPrefix(chatWait), "#/w/demo/chat/3");
  assert.equal(notificationsLogic.notificationTargetPrefix(workDirIssue), "#/settings/workspaces");

  assert.equal(notificationsLogic.matchesTargetHash("#/agents/tools", "#/agents/tools"), true);
  assert.equal(notificationsLogic.matchesTargetHash("#/agents/tools/new", "#/agents/tools"), true);
  assert.equal(notificationsLogic.matchesTargetHash("#/w/demo/chat/3", "#/w/demo/chat/3"), true);
  assert.equal(notificationsLogic.matchesTargetHash("#/w/demo/chat/30", "#/w/demo/chat/3"), false);

  const closed = new Set();
  const notices = notificationsLogic.selectPopupNotices([agentIssue, chatWait, workDirIssue], {
    closedIds: closed,
    workspace: "demo",
    hash: "#/agents/tools/new",
    onClose: (id) => closed.add(id),
  });
  assert.deepEqual(notices.map((n) => n.key), ["n:21", "n:22"]);
  assert.deepEqual([...closed], [20]);
});
