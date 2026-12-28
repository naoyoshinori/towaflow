# Execution Model & Notifications

This document describes the lifecycle of Tasks, Queues, Jobs, and Notifications in TowaFlow.

## Task, Queue, and Job Relationships

- A **Task** holds the work description (`title`, `content`, `status`, `archived`, `pinned`). It does not own an agent, preset, or workflow.
- A **Queue** belongs to one Workspace, owns default execution settings (`preset_id`, `workflow_id`, optional `work_directory` override), and executes at most **one active Job at a time** in `queue_position` order.
- A **Job** is an execution attempt of a Task in a Queue. A Job may override `preset_id` or `workflow_name` while waiting; once started (`JobService.begin_next()`), the Job snapshots the Task's current `title`/`content` and freezes its resolved Preset and Workflow.

### Execution Resolution Order

| Target | Priority 1 | Priority 2 | On missing / unset |
| --- | --- | --- | --- |
| **Job Preset** | `jobs.preset_id` | `queues.preset_id` | Unset Preset refuses Queue start (`409`) or stops Queue (`PRESET_NOT_CONFIGURED`); deleted explicit Preset or Agent Tool stops Queue |
| **Job Workflow** | `jobs.workflow_id` | `queues.workflow_id` | Unset Workflow is skipped; deleted explicit Workflow stops Queue (`WORKFLOW_NOT_FOUND`) |
| **Chat Agent** | `chats.agent_tool_id` | — | Unset or deleted Agent Tool fails Chat turn |

## Job & Queue State Machines

### Job States

```text
queued ⇄ on_hold
  │
  ▼ (claimed by QueueWorker)
running ⇄ user_input_required
  │
  ├── (agent succeeds + workflow configured) ──▶ verifying ──▶ completed | failed
  ├── (agent succeeds, no workflow) ─────────────────────────▶ completed
  ├── (agent fails) ─────────────────────────────────────────▶ failed
  └── (cancelled from queued/on_hold/running/verifying/user_input_required) ─▶ cancelled
```

- **Waiting states (`queued`, `on_hold`)**: Only `queued` jobs are eligible for execution. `on_hold` jobs keep their `queue_position` and are skipped.
- **Active states (`running`, `verifying`, `user_input_required`)**: Cannot be deleted (`409 conflict`) and block destructive Workspace/ContainerProfile changes (`409 conflict`).
- **Terminal states (`completed`, `failed`, `cancelled`)**: Immutable execution outcome. Finished Jobs still support follow-up interactive messages via their Conversation.
- **Crash recovery**: On daemon startup, any Job left in `running`, `verifying`, or `user_input_required` is reconciled to `failed`, and orphaned process groups or Docker Compose projects recorded in `running_processes` are terminated.

### Queue States

- `idle`: Not actively dispatching waiting Jobs.
- `running`: Actively dispatching eligible `queued` Jobs one at a time until the Queue drains, encounters a fatal configuration stop reason, or is stopped/cancelled.
- `stopping`: Draining or cancelling the current Job before returning to `idle`.

## Notifications

Notifications are installation-wide records (`GET /api/v1/notifications`) filtered by the caller's read visibility on the source resource. Clients map the stable `kind` identifier to UI copy—no localized message strings are stored in the database.

| Policy | Kinds | Severity | Dismissal |
| --- | --- | --- | --- |
| **`user`** (events) | `job_failed`, `job_completed`, `job_cancelled` | `error` / `info` | Dismissed explicitly via `POST /api/v1/notifications/{id}/dismiss` (idempotent `204`) |
| **`system`** (live conditions) | `job_user_input_required`, `chat_user_input_required`, `configuration_issue` | `action` / `warning` | Reconciled automatically when the condition resolves; manual dismiss returns `409 conflict` |

Configuration issues currently surfaced by `services/config_issues.py`:
- **System** (visible to `admin`): `no_active_workspace`, `no_agent_registered`
- **Workspace** (visible to `viewer`+): `no_queue`, `no_work_directory`, `missing_container_profile`
- **Queue** (visible to `viewer`+): `queue_preset_no_agent`

Notification changes publish the system-wide `"notifications"` area over `GET /api/v1/events` after commit.

## Related Documents

- [Architecture & Domain Model](architecture.md)
- [Web API & Realtime Events](web-api.md)
- [Agents & MCP](agents.md)
- [Container Isolation](container-isolation.md)
