# Architecture & Domain Model

TowaFlow is a single-daemon local control plane for AI coding agents. The daemon owns the SQLite database, HTTP API, web UI, agent execution, and audit log; the CLI is a thin HTTP client for business operations.

## Package Layering

Dependencies flow strictly downward. Cycles (both top-level and lazy runtime imports) and reverse-layer imports are caught by `tests/unit/test_architecture_boundaries.py`.

| Layer | Package | Role | Allowed internal imports |
| --- | --- | --- | --- |
| 0 | `towaflow.infra` | Pure utilities: validation, paging, auth primitives, redaction, logging, request policy, SSE primitives | `infra` only (no FastAPI, SQLAlchemy, or Pydantic) |
| 1 | `towaflow.database` | SQLite engine, schema, ORM tables, migrations, seed data, transaction hooks | `infra`, `database` |
| 2 | `towaflow.config` | Configuration loading, home layout, defaults | `infra`, `config` |
| 3 | `towaflow.execution` | Host process registry/runner, Docker Compose runtime, workspace container manager, artifact storage | `infra`, `database`, `execution` |
| 4 | `towaflow.services` | Domain services and transaction boundaries | `infra`, `database`, `config`, `execution`, `services` |
| 5 | `towaflow.agents` | Agent adapter contract, ACP/Command adapters, ACP session pool, turn recorder, auto-approver, MCP server | `infra`, `execution`, `agents` |
| 6 | `towaflow.orchestration` | Daemon runtime, queue worker, job/chat turn runtimes, change notifier, container coordinator | `infra`, `database`, `config`, `execution`, `services`, `agents`, `orchestration` |
| 7 | `towaflow.api` | FastAPI app, routes, Pydantic schemas, middleware, static web UI | `infra`, `database`, `config`, `execution`, `services`, `agents`, `orchestration`, `api` |
| 8 | `towaflow.cli` | Daemon lifecycle commands (`init`, `start`, `stop`, `doctor`, `logs`), MCP bridge, and HTTP API client commands | `infra`, `database`, `config`, `execution`, `services`, `agents`, `orchestration`, `api`, `cli` |

Key structural invariants:
- **`mcp_server` isolation**: `towaflow.agents.mcp_server` is a minimal stdio bridge invoked only by `towaflow.cli.mcp`. It communicates with the daemon over HTTP (`TOWAFLOW_TURN_URL`) and does not import `database`, `services`, `orchestration`, or `api`.
- **Shared conversation core**: `services.conversations` is shared by both `services.chats` and `services.job_messages` without depending on either.
- **Catalog decoupling**: Global catalog services (`services.knowledge`, `services.presets`, `services.agent_tools`, `services.container_profiles`) do not import Work or Conversation services or tables.
- **Execution decoupling**: `towaflow.execution` never imports `agents`, `services`, or `orchestration`. Container-to-agent coordination (active-agent guards, idle session eviction) lives in `orchestration.workspace_container_coordinator`.
- **Transport-agnostic ACP**: `AcpSessionPool`, `AcpRpcTransport`, `AcpTurnRunner`, and `AcpAdapter` operate against the `AcpTransportBackend` protocol (`HostAcpClient` or `DockerComposeAcpClient`).

## Bounded Contexts & Domain Model

### Work Management
- **Workspace**: Scopes work directories, tasks, chats, queues, jobs, workflows, and workspace permission rules. Publicly identified by immutable `name`. Supports `execution_mode` (`host` or `docker`) and an optional `ContainerProfile`.
- **Task**: A unit of work (`title`, `content`, `status`, `archived`, `pinned`) numbered per workspace (`task_number`). Tasks carry no agent, preset, or workflow configuration.
- **Queue**: An ordered execution lane within a workspace (`queue_number`) owning default execution settings (`preset_id`, `workflow_id`, optional `work_directory` override) and running at most one job at a time.
- **Job**: An immutable execution attempt of a Task in a Queue (`job_number`). Snapshots Task title/content and resolves effective Preset and Workflow at execution start.
- **Workflow**: A workspace-scoped verification command run after a Job's agent stage completes.

### Conversations & Turns
- **Chat**: An interactive multi-turn session in a workspace (`chat_number`) bound to an `AgentTool` and optional ACP configuration.
- **Conversation & Message**: Append-only structured stream (`text`, `tool_call`, `request_event`, `system_notice`) shared by both Chats and Jobs.
- **AgentRequest**: A pending permission prompt or interactive question emitted by an agent turn, resolved once through the API or auto-approval rules.

### Agent & Knowledge Catalog (Global)
- **AgentTool**: A named external agent CLI (`acp` or `command` adapter).
- **AgentPreset**: A reusable combination of `AgentTool`, ACP configuration, and instruction text.
- **Knowledge**: Reusable workspace-independent instructions and reference notes.
- **ContainerProfile**: A named Docker Compose definition and target service for isolated ACP execution.

### Platform & Governance
- **ApiToken**: Role-scoped (`viewer`, `user`, `admin`) and workspace-scoped bearer credentials.
- **Notification**: User-dismissible event notifications and system-reconciled live condition alerts.
- **AuditLog**: Append-only, secret-redacted record of state-changing and security-relevant events.

## Logging Ownership

TowaFlow separates diagnostic output into three distinct layers:

| Layer | Storage | Audience | Retention / Notes |
| --- | --- | --- | --- |
| **Daemon process log** | `$TOWAFLOW_HOME/daemon.log` | Operators (`towaflow logs`) | Rotating file, secret-redacted, readable when daemon is stopped |
| **Audit log** | SQLite `audit_logs` (`GET /api/v1/audit`) | Admins / compliance | Append-only structured events, secret-redacted, no secrets or payloads |
| **Job execution artifacts** | `{work_directory}/.towaflow/logs/{workspace}/{job}/` (fallback: `$TOWAFLOW_HOME/workspaces/{workspace}/logs/{job}/`) | Users / debugging | `workflow.log` (10 MiB split parts) and `summary.json`; byte-range readable via API |

## Related Documents

- [Database Design](database.md)
- [Web API & Realtime Events](web-api.md)
- [Execution Model & Notifications](execution-model.md)
- [Agents & MCP](agents.md)
- [Container Isolation](container-isolation.md)
- [Security](security.md)
