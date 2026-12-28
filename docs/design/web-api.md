# Web API & Realtime Events

TowaFlow's HTTP API (`/api/v1`) is the sole business interface shared by the Web UI and CLI. The complete endpoint list and request/response schemas are generated from FastAPI/Pydantic in [Web API Reference](../generated/web-api-v1.md) and [OpenAPI 3.1](../generated/openapi-v1.json) (with TypeScript types in `docs/generated/api-v1.d.ts`).

## Design Conventions

- **Public identifiers**: Workspaces and global definitions are addressed by immutable `name`; workspace-scoped entities use sequential numbers (`task_number`, `chat_number`, `queue_number`, `job_number`). Internal database IDs are never exposed in paths or responses.
- **Optimistic concurrency**: Mutable resources return a weak `ETag` based on `version` and require `If-Match` on `PATCH` updates. Mismatches return `412 precondition_failed`.
- **Idempotency**: Mutating `POST` endpoints support the `Idempotency-Key` header (scoped per principal and route) to make client retries safe.
- **Uniform error envelope**: All errors return `{"error": {"code", "message", "fields?"}}` with secret redaction applied. Standard codes include `invalid_request` (`400`), `unauthorized` (`401`), `forbidden` (`403`), `not_found` (`404`), `conflict` (`409`), `precondition_failed` (`412`), `payload_too_large` (`413`), and `rate_limited` (`429`).
- **Hide-on-unauthorized**: Out-of-scope or unknown workspaces and workspace-scoped resources return `404 not_found` before checking write permissions so resource existence is not leaked across workspace scopes.

## Pagination & List Patterns

| Pattern | Response shape | Used by |
| --- | --- | --- |
| **Offset pagination** | `PagedResponse[T]` (`items`, `page_info: {page, page_size, total, total_pages}`) | Tasks, Jobs, Workspaces, Catalog definitions, Audit log |
| **Cursor pagination** | `CursorResponse[T]` (`items`, `page_info: {has_more, next_cursor}`) | Chats, Knowledge (opaque base64url cursor; invalid cursor returns `400`) |
| **Append-only stream** | `StreamResponse[T]` (`items`, `page_info: {has_more, next_after_id}`) | Chat and Job messages (`after_id`, `limit`, repeatable `role` and `kind`) |
| **Bounded list** | `ListResponse[T]` (`items`) / `NotificationListResponse` (`items`, `active_count`) | Queues, Queue Jobs, Agent Requests, Active Notifications |

## Key Resource Semantics

- **Task & Chat archiving and pinning**: List endpoints default to `archive=active` (`active|archived|all`). Pinned items sort first (newest pin first), followed by recency. Archived Tasks cannot spawn new Jobs, and running or queued Tasks cannot be archived. Sending a message to an archived Chat automatically unarchives it; creating a Task from an archived Chat remains allowed.
- **Reference summaries**: References to `AgentTool`, `Workflow`, or `AgentPreset` serialize as `{"name", "display_name", "status": "ok"|"missing"}` (or `{"id", "name", "status"}` for Presets), or `null` when unset.
- **Queue ordering & Job deletion**: `PUT .../queues/{queue_number}/order` atomically reorders all waiting (`queued`, `on_hold`) jobs. `PATCH` on a waiting job may toggle `queued` ↔ `on_hold` but cannot detach a job from its queue; removing a waiting job uses `DELETE .../jobs/{job_number}` (active jobs reject deletion with `409 conflict`).
- **Workspace & Container Profile mutations**: Changing `execution_mode` or `container_profile_name` on a Workspace, destroying a Workspace container (`DELETE .../container`), or updating/deleting a referenced `ContainerProfile` requires `admin` and returns `409 conflict` while any agent is active in an affected workspace.
- **Audit log**: `GET /api/v1/audit` (System `audit` grant) supports exact filters (`kind`, `who`, `client`), substring search (`q`), UTC-zoned `from`/`to` bounds, sorting, and pagination.

## Realtime Events (SSE)

TowaFlow uses Server-Sent Events (no WebSockets) across two channels:

### 1. Workspace & System Change Notifications (`GET /api/v1/events`)

`GET /api/v1/events` is a lightweight invalidation stream—it never transmits entity bodies or secrets.

- **Events**:
  - `hello`: Sent on connect with current sequence metadata.
  - `change`: Emitted after a database transaction commits (via post-commit hooks), naming `workspace` (`str | null`), changed `areas` (e.g., `tasks`, `chats`, `queues`, `jobs`, `workspaces`, `definitions`, `notifications`), and optional bounded public `targets`.
  - Periodic keepalive comments prevent proxy idle timeouts.
- **Authorization & filtering**: Every event is filtered against the subscriber's live principal and workspace scope before dispatch. If a token is revoked or expires while connected, the stream closes promptly.
- **Client behavior**: Clients treat `change` events as cache invalidation signals and re-fetch affected endpoints. On reconnect or sequence gap, clients perform a full refresh of visible views.

### 2. Live Agent Turn Stream (`GET .../agent-events`)

Chat and Job turn streams (`GET /api/v1/workspaces/{workspace_name}/chats/{chat_number}/agent-events` and `.../jobs/{job_number}/agent-events`) stream incremental turn activity (text deltas, tool calls, permission/question requests, turn completion) for an active turn while durable messages are persisted to `messages`.

## CLI as an HTTP API Client

The CLI and Web UI share the exact same daemon-owned business rules:

- **Business commands** (`workspace`, `task`, `queue`) always talk to the running daemon over Web API v1 using connection metadata and the Startup Token from `$TOWAFLOW_HOME/daemon.json` (`Authorization: Bearer <token>`). The CLI never opens SQLite directly for business operations and never auto-starts the daemon.
- **Local administration commands** (`init`, `doctor`, `start`, `stop`, `restart`, `status`, `logs`) operate locally on `$TOWAFLOW_HOME` and remain usable when the daemon is stopped.

## Related Documents

- [Web API Reference (Generated)](../generated/web-api-v1.md)
- [Database Design](database.md)
- [Validation & Limits](validation.md)
- [Security](security.md)
- [Execution Model & Notifications](execution-model.md)
