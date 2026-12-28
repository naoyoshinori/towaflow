# Database Design

TowaFlow uses a single local SQLite database at `$TOWAFLOW_HOME/towaflow.db`. The physical table, column, index, and foreign-key inventory is generated directly from the ORM models in [Database Schema](../generated/schema-v1.md).

## Core Principles

- **SQLite WAL mode & foreign keys**: Every connection enables `PRAGMA foreign_keys = ON`, `journal_mode = WAL`, and a busy timeout so concurrent readers never block writers.
- **Single-writer serialization**: `Database.transaction()` opens `BEGIN IMMEDIATE` before reading state, serializing writers so state transitions (queue starts, job cancellations, token revocations, permission claims) are decided atomically. `Database.read()` uses a deferred read transaction.
- **Internal IDs vs. public identifiers**: Integer primary keys (`id`) are strictly internal. Public APIs expose immutable slugs (`name`) for global/workspace entities and per-workspace sequential numbers (`task_number`, `chat_number`, `queue_number`, `job_number`).
- **Optimistic concurrency**: Mutable definitions and records carry an integer `version` column mapped to HTTP `ETag` / `If-Match`.
- **Single-daemon ownership**: Only the running daemon reads or writes business tables during normal operation. The CLI accesses business data exclusively through the HTTP API.

## Reference & Deletion Semantics

Deleting a catalog or workspace definition (`AgentTool`, `AgentPreset`, `Workflow`, `ContainerProfile`) is never blocked by existing references:

- **Mutable configuration references** (`agent_presets.agent_tool_id`, `workspaces.container_profile_id`, `workspaces.last_agent_tool_id`, `queues.preset_id`, `queues.workflow_id`) use `ON DELETE SET NULL`. If clearing a reference leaves a resource unrunnable, runtime checks fail clearly and configuration-issue notifications surface the gap.
- **Historical & explicit override references** (`chats`, `jobs`) preserve a denormalized public name snapshot alongside the nullable foreign key. When the referenced definition is deleted, API responses report `{"name": "...", "display_name": null, "status": "missing"}` without exposing internal IDs.
- **Cascading ownership**: Deleting a `Job` cascades to its `Conversation`, `Message`, and `AgentRequest` rows (`ON DELETE CASCADE`) and compacts `queue_position` for waiting jobs in the same transaction.

## Transaction Hooks & Post-Commit Side Effects

Services never emit SSE change notifications or trigger in-process wakeups inside an uncommitted transaction. Instead, `Database` provides commit-scoped hooks (`src/towaflow/services/database_hooks.py`):

1. During a `Database.transaction()` block, services register post-commit callbacks (e.g., recording changed areas/targets for `ChangeNotifier` or waking a queue worker).
2. If the transaction rolls back or raises an exception, all registered hooks are discarded—rolled-back changes are never announced.
3. Immediately after `COMMIT` succeeds, hooks execute in registration order outside the write lock, keeping SQLite write transactions short and preventing lock contention with SSE broadcast or worker wakeups.

## Schema Versioning

- `SCHEMA_VERSION` in `src/towaflow/database/schema.py` is stored in SQLite `PRAGMA user_version`.
- On startup, `check_database()` verifies that the on-disk schema version matches the application's expected version before serving traffic.
- Regenerate the physical schema documentation with `python tools/export_schema.py` and verify drift with `python tools/export_schema.py --check`.

## Related Documents

- [Database Schema (Generated)](../generated/schema-v1.md)
- [Architecture & Domain Model](architecture.md)
- [Web API & Realtime Events](web-api.md)
- [Validation & Limits](validation.md)
