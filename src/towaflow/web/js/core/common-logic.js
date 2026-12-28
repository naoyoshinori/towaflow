export const STAGES = ["todo", "in_progress", "done"];

// The Job states, in one place. `group`: waiting (in the Queue's order, not started), running (occupies the Queue's
// slot) or finished. `asking`: the Job waits for a person.
export const JOB_STATES = {
  queued: { label: "Queued", group: "waiting" },
  on_hold: { label: "On hold", group: "waiting" },
  running: { label: "Running", group: "running" },
  verifying: { label: "Verifying", group: "running" },
  user_input_required: { label: "Waiting for your reply", group: "running", asking: true },
  completed: { label: "Completed", group: "finished" },
  failed: { label: "Failed", group: "finished" },
  cancelled: { label: "Cancelled", group: "finished" },
};

const jobStates = (test) => Object.keys(JOB_STATES).filter((state) => test(JOB_STATES[state]));
export const JOB_WAITING = jobStates((s) => s.group === "waiting");
export const JOB_RUNNING = jobStates((s) => s.group === "running");
export const JOB_FINISHED = jobStates((s) => s.group === "finished");
export const JOB_ASKING = jobStates((s) => s.asking);

export const LABEL = {
  todo: "To Do", in_progress: "In progress", done: "Done",  // Task
  ...Object.fromEntries(Object.entries(JOB_STATES).map(([state, { label: text }]) => [state, text])),  // Job
  idle: "Idle", stopped: "Stopped",  // Queue (running is shared with the Job)
  active: "Active", revoked: "Revoked", expired: "Expired",  // Token
};

export const label = (status) => LABEL[status] || status;

export const taskLabel = (task) => `TASK#${task.number}`;  // what people see; URLs say workspace and number

// The title a message gets as a Task or a Knowledge item: its first line without the Markdown marks, at most 80
// characters (the same rule as Add as Task, chats.py).
export function titleFromMessage(text, fallback = "Untitled") {
  let line = (text || "").split("\n").map((x) => x.trim()).find(Boolean) || fallback;
  line = line.replace(/^(?:#{1,6}\s*|[-*+]\s+|\d+[.)]\s+)/, "").replace(/^[*_`]+|[*_`]+$/g, "").trim();
  return (line || fallback).slice(0, 80);
}

// Lightweight change-detection fingerprints for high-frequency SSE views (avoids full-object JSON.stringify).
export function taskFingerprint(task) {
  if (!task) return "";
  const job = task.latest_job;
  return [
    task.number,
    task.version ?? "",
    task.updated_at || "",
    task.pinned_at || "",
    task.status || "",
    task.archived ? 1 : 0,
    task.chat_number ?? "",
    job ? `${job.number ?? ""}:${job.state || ""}:${job.queue_name || ""}:${job.queue_position ?? ""}` : "",
  ].join("|");
}

export function jobFingerprint(job) {
  if (!job) return "";
  return [
    job.number,
    job.version ?? "",
    job.state || "",
    job.queue_name || "",
    job.queue_position ?? "",
    job.updated_at || "",
    job.started_at || "",
    job.finished_at || "",
    job.task_number ?? "",
    job.task_title || "",
    job.agent_config_name || "",
    job.error_message || "",
    job.exit_code ?? "",
  ].join("|");
}

export function queueFingerprint(queue) {
  if (!queue) return "";
  return [
    queue.number,
    queue.version ?? "",
    queue.name || "",
    queue.state || "",
    queue.paused ? 1 : 0,
    queue.work_directory || "",
    queue.preset?.id ?? "",
    queue.preset?.name || "",
    queue.workflow?.name || "",
    queue.workflow_name || "",
    queue.agent_tool?.name || "",
    queue.agent_tool?.status || "",
    queue.agent_config_name || "",
    queue.updated_at || "",
  ].join("|");
}
