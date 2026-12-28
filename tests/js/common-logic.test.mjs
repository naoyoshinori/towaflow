// Pure unit tests for src/towaflow/web/js/core/common-logic.js.

import test from "node:test";
import assert from "node:assert/strict";

import {
  JOB_ASKING,
  JOB_FINISHED,
  JOB_RUNNING,
  JOB_STATES,
  JOB_WAITING,
  STAGES,
  jobFingerprint,
  label,
  queueFingerprint,
  taskFingerprint,
  taskLabel,
  titleFromMessage,
} from "../../src/towaflow/web/js/core/common-logic.js";

test("job state groups partition JOB_STATES cleanly and label falls back to raw status", () => {
  assert.deepEqual(STAGES, ["todo", "in_progress", "done"]);
  assert.deepEqual(JOB_WAITING, ["queued", "on_hold"]);
  assert.deepEqual(JOB_RUNNING, ["running", "verifying", "user_input_required"]);
  assert.deepEqual(JOB_FINISHED, ["completed", "failed", "cancelled"]);
  assert.deepEqual(JOB_ASKING, ["user_input_required"]);

  const grouped = [...JOB_WAITING, ...JOB_RUNNING, ...JOB_FINISHED];
  assert.deepEqual(grouped.sort(), Object.keys(JOB_STATES).sort());

  assert.equal(label("in_progress"), "In progress");
  assert.equal(label("user_input_required"), "Waiting for your reply");
  assert.equal(label("idle"), "Idle");
  assert.equal(label("custom_unknown_state"), "custom_unknown_state");
  assert.equal(taskLabel({ number: 42 }), "TASK#42");
});

test("titleFromMessage strips Markdown prefixes/wrappers, skips blank lines, and caps at 80 chars", () => {
  assert.equal(titleFromMessage("", "Fallback"), "Fallback");
  assert.equal(titleFromMessage("   \n\n  \t  ", "Empty"), "Empty");
  assert.equal(titleFromMessage("\n\n### **Deploy pipeline**\nsecond line"), "Deploy pipeline");
  assert.equal(titleFromMessage("- `Fix login race`\nmore details"), "Fix login race");
  assert.equal(titleFromMessage("12) _Review PR_"), "Review PR");
  assert.equal(titleFromMessage("3. *Audit logs*"), "Audit logs");
  assert.equal(titleFromMessage("### ***"), "Untitled");

  const longLine = "# " + "a".repeat(120);
  const title = titleFromMessage(longLine);
  assert.equal(title.length, 80);
  assert.equal(title, "a".repeat(80));
});

test("taskFingerprint handles null, falsy numeric fields, and latest_job changes", () => {
  assert.equal(taskFingerprint(null), "");
  assert.equal(taskFingerprint(undefined), "");

  const base = {
    number: 1,
    version: 0,
    updated_at: "2026-01-01T00:00:00Z",
    pinned_at: null,
    status: "todo",
    archived: false,
    chat_number: null,
    latest_job: { number: 7, state: "queued", queue_name: "default", queue_position: 0 },
  };
  const fp0 = taskFingerprint(base);
  assert.notEqual(fp0, taskFingerprint({ ...base, version: 1 }));
  assert.notEqual(fp0, taskFingerprint({ ...base, archived: true }));
  assert.notEqual(fp0, taskFingerprint({ ...base, latest_job: { ...base.latest_job, state: "running" } }));
  assert.notEqual(fp0, taskFingerprint({ ...base, latest_job: { ...base.latest_job, queue_position: 1 } }));
  assert.notEqual(fp0, taskFingerprint({ ...base, latest_job: null }));
});

test("jobFingerprint and queueFingerprint detect nested and zero-valued field updates", () => {
  assert.equal(jobFingerprint(null), "");
  assert.equal(queueFingerprint(null), "");

  const job = {
    number: 5,
    version: 1,
    state: "completed",
    queue_name: "q1",
    queue_position: 0,
    updated_at: "2026-01-01T00:00:00Z",
    started_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:01:00Z",
    task_number: 2,
    task_title: "Run tests",
    agent_config_name: "fast",
    error_message: "",
    exit_code: 0,
  };
  const jfp = jobFingerprint(job);
  assert.notEqual(jfp, jobFingerprint({ ...job, exit_code: 1 }));
  assert.notEqual(jfp, jobFingerprint({ ...job, exit_code: null }));
  assert.notEqual(jfp, jobFingerprint({ ...job, agent_config_name: "deep" }));

  const queue = {
    number: 1,
    version: 2,
    name: "main",
    state: "running",
    paused: false,
    work_directory: "/repo",
    preset: { id: 3, name: "Default" },
    workflow: { name: "ci" },
    workflow_name: "ci",
    agent_tool: { name: "acp", status: "ok" },
    agent_config_name: "default",
    updated_at: "2026-01-01T00:00:00Z",
  };
  const qfp = queueFingerprint(queue);
  assert.notEqual(qfp, queueFingerprint({ ...queue, paused: true }));
  assert.notEqual(qfp, queueFingerprint({ ...queue, preset: { id: 4, name: "Default" } }));
  assert.notEqual(qfp, queueFingerprint({ ...queue, agent_tool: { name: "acp", status: "missing" } }));
});
