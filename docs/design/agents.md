# Agents & MCP

TowaFlow integrates external coding agents through a narrow adapter contract (`src/towaflow/agents/contract.py`) supporting two adapter types: **ACP** (preferred, interactive, pooled) and **Command** (one-shot subprocess).

## Agent Definitions & Selection

- **AgentTool**: Admin-managed global definition specifying `name`, `adapter_type` (`acp` or `command`), `command` argv, optional `config` (timeouts, `disable_towaflow_mcp`, ACP config options), and last probe result.
- **AgentPreset**: Reusable bundle combining an `AgentTool`, ACP configuration options, and an instruction prompt. Queues and Jobs select a Preset; Chats bind directly to an `AgentTool` (optionally initialized from a Preset in the Web UI).
- **Probing**: `POST /api/v1/agent-tools/probe` (host) and `POST /api/v1/workspaces/{workspace_name}/probe-agent` (host or ephemeral Docker container) verify executable launch and ACP handshake (`initialize` → `session/new` → optional `session/close`) without mutating workspace state.

## Turn Lifecycle & Permissions

Every Chat turn and Job agent stage runs through a unified turn lifecycle:

1. **Grant issuance**: The daemon mints an ephemeral `SessionGrant` scoped to the Workspace and active turn, and binds a `TurnRecorder` to persist messages (`text`, `tool_call`, `request_event`, `system_notice`) and stream live deltas on `GET .../agent-events`.
2. **Execution**: The adapter runs the prompt against the agent runtime (`AcpAdapter` or `CommandAdapter`).
3. **Interactive requests (`AgentRequest`)**: When an ACP agent asks for tool permission or user input, the turn transitions to waiting (`user_input_required` for Jobs) and emits a `request_event` + system notification:
   - **`AutoApprover`** checks workspace permission rules (`workspace_permission_rules`) before prompting the user. Changes targeting `.git` or `.towaflow`, or paths escaping `runtime_cwd`, can never be saved as "Allow always" rules.
   - Users resolve pending requests via the API (optionally persisting an "Allow always" rule). Duplicate identical decisions return `200`; conflicting decisions return `409`.
4. **Background activity**: After an ACP prompt returns, `AcpTurnRunner` inspects live non-MCP descendant processes (`descendant_pids` / `has_external_children`). If background work continues, the session remains tracked until completion or explicit stop.
5. **Teardown & grant revocation**: On turn completion, cancellation, or error, the `SessionGrant` is revoked immediately so subsequent out-of-turn MCP calls fail with `401`.

## ACP Adapter & Session Pooling

- **Wire protocol**: Newline-delimited JSON-RPC 2.0 over stdio (`initialize`, `session/new`, `session/resume`, `session/load`, `session/prompt`, `session/cancel`, plus server-initiated permission/request callbacks).
- **Session pooling (`AcpSessionPool`)**: Both Chats and Jobs share `AcpSessionPool`. A Chat session stays resident across follow-up turns for low latency and context preservation.
- **Session fingerprinting**: Each pooled session is keyed by a fingerprint including the tool definition, workspace directory, and resolved execution target `(execution_mode, container_profile_id, compose_yaml_sha256, service)`. Changing any of these automatically evicts and replaces stale sessions.
- **Transport abstraction (`AcpTransportBackend`)**: `AcpSession` communicates through `HostAcpClient` (host subprocess) or `DockerComposeAcpClient` (in-container `towaflow-runner`). Upper layers remain transport-agnostic.

## Command Adapter

- Runs a configured CLI command as a one-shot host subprocess with the prompt supplied via configured argument/stdin template and environment filtered through `EnvPolicy`.
- Streams output into the turn conversation and job logs; does not support interactive permission prompts, ACP session pooling, or Docker container isolation.

## Built-in MCP Server

Unless `AgentTool.config.disable_towaflow_mcp` is `true`, TowaFlow injects a built-in stdio MCP server into ACP sessions exposing workspace-scoped **Task** and **Knowledge** tools:

- **Host mode**: ACP spawns `towaflow mcp` (implemented in `towaflow-runtime`, bridged via `towaflow.cli.mcp`), which calls the daemon's `/api/v1/agent-turn/*` HTTP endpoints using `TOWAFLOW_TURN_URL` and the turn's ephemeral `TOWAFLOW_TURN_TOKEN`.
- **Docker mode**: ACP spawns `towaflow-runner mcp`, which calls `towaflow-runner`'s container-local loopback proxy (`127.0.0.1:<ephemeral_port>`) with a container-local secret. `towaflow-runner` relays calls as `mcp.request` JSON-RPC frames over stdio to the host's `TurnMcpDispatcher`, which enforces the exact same `SessionGrant` authorization and `256 KiB` payload limit without exposing host ports or host tokens.

## Related Documents

- [Architecture & Domain Model](architecture.md)
- [Execution Model & Notifications](execution-model.md)
- [Container Isolation](container-isolation.md)
- [Runner Protocol](runner-protocol.md)
- [Security](security.md)
