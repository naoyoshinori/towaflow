# Container Isolation (Docker Compose)

TowaFlow isolates **ACP Agents** (both interactive Chats and queued Jobs) inside Docker Compose-managed containers while keeping the Control Plane (Web UI, REST API, SQLite database in `$TOWAFLOW_HOME`, authentication, and orchestration) on the host. Workflows and Command Agents remain host-only.

## Architecture Overview

```text
[Host: TowaFlow Daemon]
  ├── WorkspaceContainerManager (execution) + WorkspaceContainerCoordinator (orchestration)
  │     └── Resident Compose stack per Docker Workspace (`towaflow-ws-<workspace_id>`)
  └── AcpSessionPool ──> AcpSession ──> AcpTransportBackend
                                          ├── HostAcpClient (host subprocess)
                                          └── DockerComposeAcpClient
                                                ├── mode="exec":      docker compose exec -T <service> towaflow-runner
                                                └── mode="ephemeral": docker compose run --rm --no-TTY -i <service> towaflow-runner
                                                      ▲  JSON-RPC 2.0 over stdin/stdout
                                                      ▼
[Docker Container (image with towaflow-runner)]
  ├── towaflow-runner (reports container cwd in runner.hello)
  │     ├── Container-local MCP HTTP proxy (127.0.0.1:<port>) ──> mcp.request over stdio
  │     └── ACP CLI subprocess (POSIX process group + descendant tracking)
  │           └── towaflow-runner mcp
  └── Working directory & volumes defined by image / user compose_yaml
```

## Container Lifecycle vs. Agent Process Lifecycle

Container lifetime is decoupled from individual Agent turns:

- **Resident Workspace container (`stopped` ⇄ `running`)**:
  - Each Docker-mode Workspace owns at most one resident Compose project named deterministically `towaflow-ws-<workspace_id>`.
  - Containers start on demand (`docker compose up -d`) on the first Chat or matching Job and are removed with `docker compose down --timeout 5 --remove-orphans` (never `-v` / `--volumes`, preserving user named volumes).
  - Teardown triggers: explicit `DELETE /api/v1/workspaces/{workspace_name}/container`, Workspace setting changes (`work_directory`, `execution_mode`, `container_profile_name`, `archived: true`), referenced `ContainerProfile` updates (`service` / `compose_yaml`) or deletion, or graceful daemon shutdown.
  - If a container exits externally or the host `work_directory`'s resolved path or `(st_dev, st_ino)` changes, the next execution runs `down` then `up -d`.
- **Agent processes (`exec -T`)**:
  - Chats and Jobs whose resolved `work_directory` matches the Workspace attach via `docker compose exec -T <service> towaflow-runner`. Stopping an ACP session ends only the `exec` process.
- **Ephemeral runs (`run --rm`)**:
  - Workspace agent probes, Container Profile probes, and Jobs whose Queue overrides `work_directory` to a different path run in isolated ephemeral Compose projects (`towaflow-probe-<8hex>` / `towaflow-<owner>-<id>-<8hex>`) so the Workspace's resident container is undisturbed.
- **Crash recovery**:
  - `ComposeRuntime` records every Compose project in `running_processes` (`runtime_kind="docker_compose"`) before `pull`/`run`. On startup, `ProcessRegistry.terminate_orphans()` runs `docker compose -p <project> down --timeout 5 --remove-orphans`.

### Active-Agent Protection (`409 Conflict`)

Destroying a Workspace container, changing Workspace execution settings or `work_directory`, archiving a Workspace, or updating/deleting a referenced `ContainerProfile` returns `409 conflict` whenever an affected Workspace has:
- A reserved or running interactive turn (`ChatAgentRuntime` / `AgentTurns`),
- An `AcpSession` with `busy` or `has_background_activity()`, or
- A Job in `running`, `verifying`, or `user_input_required`.

Idle resident `AcpSession` instances are evicted cleanly before teardown.

## Compose Delegation & Minimal Override

Working directory, bind mounts, and container user identity are owned by the container image and user-authored `compose_yaml`. At launch, `ComposeRuntime` writes `compose.yaml` and a minimal generated `override.yaml` to a `0700` temp directory and invokes Docker Compose with `-f compose.yaml -f override.yaml`.

`override.yaml` injects only:
- `init: true` (PID 1 zombie reaping)
- `labels`: `towaflow.managed=true`, `towaflow.project=<project>` (plus `towaflow.scope=workspace`, `towaflow.workspace=<name>` for resident stacks)
- For resident Workspace containers: `restart: "no"` and a signal-responsive standby shell entrypoint/command so containers stay alive for `exec -T` and exit promptly on `down`
- Key-only `environment:` entries for explicitly forwarded `security.pass_env` keys and safe locale/terminal variables (`TZ`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TERM`)—never literal secret values and never host-path variables (`PATH`, `HOME`, `TOWAFLOW_HOME`, `TOWAFLOW_WORK_DIR`, etc.)

TowaFlow does **not** inject `volumes:`, `working_dir:`, or `user:`:
- **Opt-in host mounts**: When `work_directory` is configured, `TOWAFLOW_WORK_DIR` and `TOWAFLOW_WORK_DIR_NAME` are passed to the `docker compose` CLI process for `${...}` interpolation in `compose_yaml` (never forwarded into the container environment). Profiles that omit `${TOWAFLOW_WORK_DIR}` run fully isolated without requiring a host `work_directory`.
- **Two-phase startup**: Image preparation runs `docker compose pull --policy missing` with an extended cancellable timeout (default `300s`) before the `runner.hello` and ACP handshake (`startup_timeout_sec`, default `30s`).
- **Dynamic container `cwd`**: `towaflow-runner` reports its live `os.getcwd()` in `runner.hello`. The host validates it as an absolute POSIX path and uses it as `runtime_cwd` for ACP sessions and `container_mode=True` permission rules (`PurePosixPath`, without inspecting host symlinks).

## Security Boundaries

- **Admin-only authoring**: `ContainerProfile` CRUD and Workspace `execution_mode` / `container_profile_name` updates require `admin`.
- **Static YAML checks**: `compose_yaml` is parsed with `yaml.safe_load`, capped at `64 KiB`, must define `services.<service>`, and rejects any bind mount overlapping `$TOWAFLOW_HOME` (literally or via `${TOWAFLOW_WORK_DIR}`).
- **No host token or port exposure**: Built-in MCP traffic tunnels over stdio (`mcp.request`); the daemon stays bound to `127.0.0.1` and works even under `network_mode: none`.
- **Port conflict warning**: Container Profile probes warn if fixed host `ports:` are published.

## Distribution Ecosystem

| Repository / Package | Role |
| --- | --- |
| `towaflow-runtime` | Pure Python 3.12+ shared package (`mcp` only): POSIX process-tree utilities, MCP stdio server, runner protocol constants |
| `towaflow-runner` | Pure Python 3.12+ in-container worker (`towaflow-runner` & `towaflow-runner mcp`) |
| `towaflow-images` | Multi-arch (`linux/amd64`, `linux/arm64`) GHCR images: `towaflow-base` and `towaflow-antigravity` |
| `towaflow` | Host Control Plane daemon, API, Web UI, and CLI |

## Related Documents

- [Runner Protocol](runner-protocol.md)
- [Container Profiles Guide](../container-profiles.md)
- [Agents & MCP](agents.md)
- [Security](security.md)
