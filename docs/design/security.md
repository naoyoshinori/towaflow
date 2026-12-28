# Security

TowaFlow is a local-first daemon that executes external agent CLIs and shell workflows on the operator's behalf. Its security design focuses on strict local-by-default exposure, layered authentication/authorization, CSRF and browser isolation, subprocess environment hygiene, and universal secret redaction.

## Authentication & Sessions

TowaFlow accepts two kinds of bearer credentials (`Authorization: Bearer <token>`):

- **Startup token**: Bootstrap credential generated at daemon startup (or supplied via `TOWAFLOW_LAUNCH_TOKEN`), stored in `$TOWAFLOW_HOME/daemon.json` with owner-only permissions. Carries full daemon/admin privileges and is used by the CLI.
- **API token**: Issued and revoked through the Web API with a role (`viewer`, `user`, or `admin`) and workspace scope (`["*"]` or explicit workspace names; `admin` tokens always apply to `["*"]`). Secrets have 256 bits of entropy, are returned once at creation, and are stored only as SHA-256 hashes. Revocation and expiration take effect immediately.

### Browser Web Sessions

The Web UI exchanges a startup token or API token via `POST /api/v1/auth/session` for an in-memory 256-bit random session ID stored in the `towaflow_session` cookie:

- Attributes: `HttpOnly`, `SameSite=Strict`, `Path=/api/v1`, plus `Secure` when served over HTTPS.
- Sessions inherit the live permissions and workspace scope of their source token; revoking or expiring the source token immediately invalidates all derived sessions.
- Sessions end on `POST /api/v1/auth/logout`, token revocation/expiration, daemon restart, or idle/absolute timeout (see [Configuration](../configuration.md)).

### Authorization Model

- **Workspace roles**: `viewer` (read-only), `user` (work operations: tasks, chats, queues, jobs, workspace `work_directory`), `admin` (full workspace + system administration, including `AgentTool`, `ContainerProfile`, `execution_mode`, `ApiToken`, and `AuditLog`).
- **Turn-scoped MCP grants**: Each active agent turn receives an ephemeral `SessionGrant` bound to its workspace, role, and turn lifetime. Idle or out-of-turn MCP requests are rejected with `401`.

## Network, Origin & CSRF Protection

- **Loopback by default**: The daemon binds to `127.0.0.1` by default. Binding to non-loopback addresses requires explicit configuration and is protected by `Host` header validation and reverse-proxy trust rules (`ui.trusted_proxies`).
- **The origin of a request**: Derived from the effective scheme (respecting `X-Forwarded-Proto` only from trusted proxies), `Host`, and port.
- **Origin & CORS enforcement**:
  - State-changing requests authenticated by a session cookie **must** include an `Origin` header matching the request's own origin; missing or mismatched origins return `403 forbidden`.
  - Cross-origin requests with Bearer tokens are permitted only when `Origin` explicitly matches an entry in `ui.allowed_origins` (never with cookies or `Access-Control-Allow-Credentials`).
  - Malformed or `null` origins are rejected with `403 forbidden` before authentication.
- **Security headers & CSP**: Responses include strict `Content-Security-Policy` (no inline scripts or unsafe eval), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`.

## Executor Isolation

- **Trust boundary**: `AgentTool.command`, `Workflow.command`, `ContainerProfile.compose_yaml`, and Workspace `execution_mode` are `admin`-only configurations. They execute code with the permissions of the host daemon user (in host mode) or inside a Docker Compose service (in docker mode).
- **Environment filtering (`EnvPolicy`)**: Child processes (ACP agents, Command agents, Workflows) receive a minimal allowlist of standard environment variables by default (`security.env_policy = "allowlist"`), plus keys explicitly listed in `security.pass_env`. `TOWAFLOW_LAUNCH_TOKEN` is **always** withheld—even under `inherit` or `pass_env`.
- **Container isolation**: In Docker mode, agents run inside a Compose container via `towaflow-runner`. `$TOWAFLOW_HOME` (SQLite DB, `config.toml`, `daemon.json`, daemon logs) is never mounted, and host credentials never enter the container; MCP calls are relayed over stdio with a container-local ephemeral secret. See [Container Isolation](container-isolation.md).
- **Process-group containment**: Subprocesses run in isolated POSIX process groups (`start_new_session=True`) tracked in `running_processes` so cancellations and crash recovery terminate descendant trees reliably.

## Secret Redaction & Known Limits

`towaflow.infra.redaction` masks sensitive values recursively across mappings, argument lists (`--token ...`, `--password=...`), and free-form text (`Bearer`/`Basic` headers, `user:pass@` URLs, query parameters, `key=value` / `"key": "value"` pairs matching secret key names such as `authorization`, `cookie`, `token`, `password`, `secret`, `api_key`, `credential`, `private_key`).

Redaction is applied to every persisted or user-visible diagnostic sink:
- Audit log entries (`AuditRow.detail`)
- API error messages and field errors
- Daemon logs (`daemon.log`, including structured fields and tracebacks)
- Job `summary.json`, stored notification sources, and failed-turn chat notices
- Test failure artifacts (`daemon.log`, `console.log`, `failure.txt`, `browser-trace.zip`)

Known limits:
- Arbitrary passwords embedded in unstructured free text without a recognizable key or credential shape cannot be detected automatically.
- Raw stdout/stderr of Command Agent and Workflow processes is written to job logs as produced.
- Artifact writes verify parent directories and open files with `O_NOFOLLOW`, though a TOCTOU parent-directory symlink swap between check and open is not guarded with `openat`.

## Related Documents

- [API Tokens](../api-tokens.md)
- [Configuration](../configuration.md)
- [Container Isolation](container-isolation.md)
- [Security Policy](../../SECURITY.md)
