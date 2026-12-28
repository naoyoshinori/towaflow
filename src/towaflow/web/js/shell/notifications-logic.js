// Pure notification and popup ordering/filtering logic (no DOM or browser storage dependencies).

import { agentsRoute, systemSettingsRoute, workspaceRoute } from "../core/router.js";

export const AUTO_MS = 6000;

export const ISSUES = {
  no_active_workspace: { text: "There are no active workspaces. Create a workspace to get started.", system: "workspaces", item: "new" },
  no_agent_registered: {
    text: "No Agent Tool is registered. Register one in Agents → Agent Tools.",
    hash: agentsRoute("tools", "new"),
    targetPrefix: agentsRoute("tools"),
  },
  no_queue: { text: "No queues are configured. Add a queue.", settings: "queues", item: "new" },
  no_work_directory: { text: "No work directory is configured.", system: "workspaces" },
  missing_container_profile: { text: "Docker execution mode requires a Container Profile. Select one in Workspace Settings.", system: "workspaces" },
  queue_preset_no_agent: {
    text: "The Agent Preset configured for this Queue has no Agent Tool.",
    hash: agentsRoute("presets"),
    targetPrefix: agentsRoute("presets"),
  },
};

export const SEVERITY = { error: "Error", action: "Action", warning: "Warning", info: "Info" };

const SYSTEM_SOURCES = { no_active_workspace: "admin", no_agent_registered: "admin" };

const parseTimestamp = (iso) => {
  const time = iso ? Date.parse(iso) : NaN;
  return Number.isNaN(time) ? 0 : time;
};

// Server disconnect stays pinned at the top; all other cards are ordered newest first.
export function sortPopups(entriesIterable) {
  return [...entriesIterable]
    .map((item, order) => ({ item, order }))
    .sort((a, b) => {
      const aServer = a.item.tone === "server" ? 0 : 1;
      const bServer = b.item.tone === "server" ? 0 : 1;
      if (aServer !== bServer) return aServer - bServer;
      const aTime = a.item.createdAt ?? 0;
      const bTime = b.item.createdAt ?? 0;
      if (aTime !== bTime) return bTime - aTime;
      return a.order - b.order;
    })
    .map(({ item }) => item);
}

const queueLabel = (workspaceQueues, number, sourceWorkspace = null, currentWorkspace = null) => {
  if (currentWorkspace && sourceWorkspace && sourceWorkspace !== currentWorkspace) return `#${number}`;
  const found = workspaceQueues.find((q) => q.number === number);
  return found ? `"${found.name}"` : `#${number}`;
};

const queueUrl = (source) => {
  if (!source.queue_number) return null;
  const base = workspaceRoute(source.workspace_name, "queue", source.queue_number);
  return source.job_number ? `${base}/job/${encodeURIComponent(source.job_number)}` : base;
};

// What a notification says and where it leads. An unknown kind still shows (it may come from a newer server).
export function describeNotification(item, { workspaceQueues = [], currentWorkspace = null, onOpenIssue = null } = {}) {
  const source = item.source || {};
  if (item.kind === "job_failed" && source.type === "job") {
    return {
      text: `Job #${source.job_number} failed`,
      href: workspaceRoute(source.workspace_name, "history", source.job_number),
    };
  }
  if ((item.kind === "job_completed" || item.kind === "job_cancelled") && source.type === "job") {
    const outcome = item.kind === "job_completed" ? "completed" : "cancelled";
    return {
      text: `Job #${source.job_number} ${outcome}`,
      href: workspaceRoute(source.workspace_name, "history", source.job_number),
    };
  }
  if (item.kind === "job_user_input_required" && source.type === "job") {
    return {
      text: `Job #${source.job_number} is waiting for you`,
      href: queueUrl(source),
    };
  }
  if (item.kind === "chat_user_input_required" && source.type === "chat") {
    return {
      text: `Chat #${source.chat_number} is waiting for you`,
      href: workspaceRoute(source.workspace_name, "chat", source.chat_number),
    };
  }
  if (item.kind === "configuration_issue") {
    const issue = ISSUES[source.issue];
    if (!issue) return { text: "A configuration issue needs attention.", href: null };
    const workspace = (source.type === "workspace" || source.type === "queue") ? source.workspace_name : null;
    const text = source.type === "queue" && source.issue === "queue_preset_no_agent"
      ? `Queue ${queueLabel(workspaceQueues, source.queue_number, source.workspace_name, currentWorkspace)}'s Agent Preset has no Agent Tool configured.`
      : issue.text;
    const open = onOpenIssue ? () => onOpenIssue(workspace, issue, source) : null;
    return { text, href: null, open };
  }
  return { text: item.kind, href: null };
}

export function mayDismissNotification(item, canFn) {
  const workspace = item.source?.workspace_name;
  return workspace ? canFn("user", workspace) : canFn(SYSTEM_SOURCES[item.kind] || "admin", null);
}

export function visibleToMode(item, automationEnabled) {
  return automationEnabled || !(item.kind === "configuration_issue" && item.source?.type === "queue");
}

// Shared filter for bell badge, bell list, and floating cards: system-wide or current Workspace only.
export function filterNotifications(items, { workspace = null, automationEnabled = true } = {}) {
  return items.filter((item) => {
    if (!visibleToMode(item, automationEnabled)) return false;
    const itemWorkspace = item.source?.workspace_name;
    return !itemWorkspace || itemWorkspace === workspace;
  });
}

export function pruneTrackedIds(trackedIds, activeIds) {
  const remaining = [];
  let changed = false;
  for (const id of trackedIds) {
    if (activeIds.has(id)) remaining.push(id);
    else changed = true;
  }
  return { remaining, changed };
}

const normalizeHash = (hash) => {
  if (!hash) return "";
  const clean = hash.split("?")[0].replace(/\/+$/, "");
  return clean.startsWith("#") ? clean : `#${clean}`;
};

export function matchesTargetHash(hash, targetPrefix) {
  if (!hash || !targetPrefix) return false;
  const current = normalizeHash(hash);
  const target = normalizeHash(targetPrefix);
  return current === target || current.startsWith(`${target}/`);
}

export function notificationTargetPrefix(item) {
  const source = item.source || {};
  if ((item.kind === "job_failed" || item.kind === "job_completed" || item.kind === "job_cancelled") && source.type === "job") {
    return workspaceRoute(source.workspace_name, "history", source.job_number);
  }
  if (item.kind === "job_user_input_required" && source.type === "job") {
    return queueUrl(source);
  }
  if (item.kind === "chat_user_input_required" && source.type === "chat") {
    return workspaceRoute(source.workspace_name, "chat", source.chat_number);
  }
  if (item.kind === "configuration_issue") {
    const issue = ISSUES[source.issue];
    if (!issue) return null;
    if (issue.targetPrefix || issue.hash) return issue.targetPrefix || issue.hash;
    if (issue.system) return systemSettingsRoute(issue.system);
    if (issue.settings && source.workspace_name) {
      return workspaceRoute(source.workspace_name, "settings", issue.settings);
    }
  }
  return null;
}

export function selectPopupNotices(
  items,
  { closedIds = new Set(), workspace = null, hash = "", workspaceQueues = [], onOpenIssue = null, onClose = null } = {},
) {
  const notices = [];
  for (const item of items) {
    if (closedIds.has(item.id)) continue;
    const source = item.source || {};
    if (source.workspace_name && source.workspace_name !== workspace) continue;
    if (item.kind !== "configuration_issue" && item.kind !== "job_user_input_required" && item.kind !== "chat_user_input_required") {
      continue;
    }
    if (hash && matchesTargetHash(hash, notificationTargetPrefix(item))) {
      onClose?.(item.id);
      continue;
    }
    const view = describeNotification(item, { workspaceQueues, currentWorkspace: workspace, onOpenIssue });
    notices.push({
      key: `n:${item.id}`,
      severity: item.severity || (item.kind === "configuration_issue" ? "warning" : "action"),
      text: view.text,
      href: view.href,
      onOpen: view.open,
      createdAt: parseTimestamp(item.created_at),
      createdAtIso: item.created_at || null,
      onClose: onClose ? () => onClose(item.id) : null,
    });
  }
  return notices;
}
