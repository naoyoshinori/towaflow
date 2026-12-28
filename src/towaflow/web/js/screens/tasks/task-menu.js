import { api, attempt, isAbort } from "../../core/api.js";
import { navigate, workspaceRoute } from "../../core/router.js";
import { confirmDialog, moreMenu, toast } from "../../ui/dom.js";
import { openPopupMenu } from "../../ui/menu.js";
import { JOB_FINISHED, taskLabel } from "../../core/common.js";
import { saveTaskAsTemplate } from "../knowledge/knowledge-modal.js";
import { newChatPresetMenuItems } from "../../core/presets.js";
import { backgroundAutomation, can, listPath, setChatDraft, taskPath, workspaceUrl } from "../../core/state.js";

export function isTaskInQueue(task) {
  return Boolean(task?.latest_job && !JOB_FINISHED.includes(task.latest_job.state));
}

/** @param {string | null | undefined} workspaceName @returns {Promise<any[]>} */
export async function loadWorkspaceQueues(workspaceName) {
  if (!workspaceName || !backgroundAutomation()) return [];
  try {
    return (await api("GET", listPath(workspaceName, "queues"))).items || [];
  } catch (error) {
    if (!isAbort(error)) toast("The queues could not be loaded", true);
    return [];
  }
}

/** @param {any} task @param {any} queue @param {{ done?: () => void }} [opts] */
async function enqueueTask(task, queue, { done } = {}) {
  // The Agent and Workflow are left out: the server takes the Task's, then the Workspace's defaults.
  const body = { task_number: task.number, queue_number: queue.number };
  const created = await attempt(() => api("POST", listPath(task.workspace_name, "jobs"), body));
  if (created) { toast(`Added to ${queue.name}`); done?.(); }
}

// Add a Task to a Queue of its Workspace: one Queue adds at once, several open a popup menu at the anchor.
/** @param {any} task @param {{ anchor?: HTMLElement | null, queues?: any[] | null, done?: () => void }} [opts] */
export async function addToQueue(task, { anchor = null, queues = null, done } = {}) {
  let list = Array.isArray(queues) ? queues : null;
  if (!list) {
    try { list = (await api("GET", listPath(task.workspace_name, "queues"))).items || []; } catch (error) {
      if (!isAbort(error)) toast("The queues could not be loaded", true);
      return;
    }
  }
  if (!list.length) { toast("This Workspace has no queue. Add one in Workspace settings.", true); return; }
  if (list.length === 1) { await enqueueTask(task, list[0], { done }); return; }
  if (anchor instanceof HTMLElement) {
    openPopupMenu(
      anchor,
      list.map((queue) => ({ text: queue.name, onclick: () => enqueueTask(task, queue, { done }) })),
      { label: "Add to Queue" },
    );
  }
}

// Duplicate makes a new Task from the shown one: the same body and Agent / Workflow choice under "<title> (copy)",
// To Do, and in no Chat. It is an ordinary create, so it needs no route of its own.
export async function duplicateTask(task, done) {
  const full = task.content === undefined ? await attempt(() => api("GET", taskPath(task))) : task;
  if (!full) return;
  const copy = await attempt(() => api("POST", listPath(full.workspace_name, "tasks"), {
    title: `${full.title} (copy)`, content: full.content ?? "", status: "todo",
  }));
  if (!copy) return;
  toast(`Duplicated as Task #${copy.number}`);
  done?.(copy);
}

// Open the New Chat screen pre-filled with this Task's content and an optional Preset.
// The user reviews and clicks Send to start the Chat (no automatic send).
export async function executeInNewChat(task, { preset = undefined } = {}) {
  const full = task.content === undefined ? await attempt(() => api("GET", taskPath(task))) : task;
  if (!full) return;
  const text = [full.title, full.content].filter(Boolean).join("\n\n");
  setChatDraft({
    text,
    presetId: preset === undefined ? undefined : (preset ? preset.id : null),
    agentToolName: preset?.agent_tool?.name || null,
  });
  navigate(workspaceRoute(full.workspace_name, "chat"));
}

/** @param {any} task @param {{ onChanged?: (updated?: any) => any, onDeleted?: (deleted?: any) => any, onNavigate?: (() => void) | null, chat?: any, onEdit?: ((task: any) => void) | null, presets?: any[], queues?: any[], ariaLabel?: string | null }} [opts] */
export function taskMoreMenu(task, { onChanged = () => {}, onDeleted = () => {}, onNavigate = null, chat = undefined, onEdit = null, presets = [], queues = [], ariaLabel = null } = {}) {
  const mayWork = can("user", task.workspace_name);
  const chatNumber = chat ?? task.chat_number ?? undefined;
  const startNewChat = (preset) => {
    onNavigate?.();
    executeInNewChat(task, preset === undefined ? {} : { preset });
  };
  const newChatItem = mayWork
    ? (presets.length
      ? { text: "New Chat", disabled: task.archived, children: newChatPresetMenuItems(presets, (p) => startNewChat(p), { onNewPreset: onNavigate }) }
      : { text: "New Chat", disabled: task.archived, onclick: () => startNewChat() })
    : null;
  const queueDisabled = Boolean(task.archived || isTaskInQueue(task));
  const queueItem = backgroundAutomation()
    ? (!queueDisabled && queues.length > 1
      ? {
          text: "Add to Queue",
          children: queues.map((q) => ({ text: q.name, onclick: () => enqueueTask(task, q, { done: () => onChanged() }) })),
        }
      : {
          text: "Add to Queue",
          disabled: queueDisabled,
          onclick: () => (queues.length === 1
            ? enqueueTask(task, queues[0], { done: () => onChanged() })
            : addToQueue(task, { done: () => onChanged() })),
        })
    : null;
  const items = [
    ...(!mayWork ? [] : [
      onEdit ? { text: "Edit", onclick: () => onEdit(task) } : null,
      newChatItem,
    ]),
    chatNumber !== undefined && chatNumber !== null
      ? { text: "Go to Chat", onclick: () => { onNavigate?.(); navigate(workspaceUrl("chat", chatNumber)); } }
      : null,
    ...(!mayWork ? [] : [
      { text: "Make a copy", onclick: () => duplicateTask(task, onChanged) },
      { text: "Save as template", disabled: !can("user", null), onclick: () => saveTaskAsTemplate(task) },
      queueItem,
      { text: task.archived ? "Unarchive" : "Archive", dividerBefore: true, onclick: async () => {
        if (await attempt(() => api("PATCH", taskPath(task), { archived: !task.archived }))) { toast(task.archived ? "Unarchived" : "Archived"); onChanged(); }
      } },
      { text: "Delete", danger: true, onclick: () => {
        confirmDialog("Delete this Task?", async () => {
          if (await attempt(() => api("DELETE", taskPath(task))) !== undefined) {
            toast("Task deleted");
            onDeleted();
            onChanged();
          }
        }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
      } },
    ]),
  ].filter(Boolean);
  if (!items.length) return null;
  return moreMenu(items, { ariaLabel: ariaLabel || `More actions for ${taskLabel(task)}`, class: "iconbtn small task-menu" });
}

// The menu of a Task in the Chat screen's right panel.
export function chatTaskMenu(task, refresh, { onEdit = null, presets = [], queues = [] } = {}) {
  return taskMoreMenu(task, { onChanged: refresh, onEdit, presets, queues });
}
