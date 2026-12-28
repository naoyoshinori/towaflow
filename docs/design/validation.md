# Validation & Limits

Input validation is enforced consistently across the HTTP middleware, Pydantic schemas, and domain services (`src/towaflow/infra/validation.py` and `src/towaflow/infra/request_policy.py`).

## Public Identifier Rules

Named public identifiers (`Workspace.name`, `AgentTool.name`, `Workflow.name`, `ContainerProfile.name`) are immutable once created and follow one strict slug rule:

- **Pattern**: `^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$` (1–64 characters, lowercase ASCII letters, digits, and interior hyphens; cannot start or end with `-`).
- **Reserved names**: URL-significant or special tokens (`new`, `create`, `edit`, `delete`, `all`, `default`, `system`, `admin`, `api`, `probe`, `probe-agent`, etc., as defined in `infra/validation.py`) are rejected where they would collide with routes or sentinel values.
- **Path safety**: Because slugs contain only `[a-z0-9-]`, they are safe to use directly in URLs, Docker Compose project names, and log directory paths without escaping or traversal risk.

## Input Validation Policy

- **UTF-8 & control characters**: All text inputs must be valid UTF-8 and must not contain NUL (`\x00`) or disallowed control characters (newlines and tabs are permitted in multi-line bodies; single-line fields reject line breaks).
- **Whitespace normalization**: Display names, titles, and identifiers strip leading/trailing whitespace; required fields reject blank strings after trimming.
- **Unknown fields**: API request models reject unknown JSON fields (`extra="forbid"`) so client typos fail loudly with `400 invalid_request`.
- **Field-level error reporting**: Validation failures return `400 invalid_request` with structured `error.fields` entries mapping field paths to redacted messages.
- **Filesystem paths**: `work_directory` paths must be absolute, must not traverse into or overlap `$TOWAFLOW_HOME`, and are validated against symlink/existence rules before execution.
- **Compose YAML**: `ContainerProfile.compose_yaml` is validated with `yaml.safe_load`, must define `services.<service>`, and must not mount `$TOWAFLOW_HOME` (literally or via `${TOWAFLOW_WORK_DIR}`).

## Request & Payload Size Limits

Limits are enforced at two layers—HTTP transport middleware (returning `413 payload_too_large` before buffering unbounded bodies) and field-level validators (returning `400 invalid_request`):

| Scope | Limit | Notes |
| --- | --- | --- |
| Default JSON API request body | `1 MiB` | Applied by request-policy middleware to standard endpoints |
| Turn MCP / agent-turn routes | `256 KiB` | Enforced on both HTTP `/api/v1/agent-turn/*` and container `mcp.request` relay |
| `ContainerProfile.compose_yaml` | `64 KiB` | UTF-8 byte length limit |
| Workspace `AGENTS.md` | `256 KiB` | Read/write cap via `/api/v1/workspaces/{workspace_name}/agents-md` |
| Task / Knowledge / Chat message content | Bounded by schema constants | Defined centrally in `infra/validation.py` |
| Query pagination limits | Tasks/Jobs/Chats/Knowledge: `1–200`; Messages: `1–500` | Out-of-range values return `400 invalid_request` |
| Response / log streaming | Byte-range `limit` capped per request | Prevents unbounded memory allocation when reading large `workflow.log` files |

## Related Documents

- [Web API & Realtime Events](web-api.md)
- [Security](security.md)
- [Container Isolation](container-isolation.md)
