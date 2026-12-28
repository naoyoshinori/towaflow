# Configuration

TowaFlow stores installation-wide daemon, network, logging, and UI settings in `$TOWAFLOW_HOME/config.toml`. Workspaces, Agents, Presets, Queues, Workflows, and UI preferences are managed in the Web UI.

## Precedence

Settings are resolved in this order:

1. `--host` and `--port` flags passed to `towaflow start` (`towaflow restart` always reads `config.toml`)
2. Environment variables (`TOWAFLOW_HOME`, `TOWAFLOW_LAUNCH_TOKEN`, `TOWAFLOW_WEB_UI_DIR`)
3. `$TOWAFLOW_HOME/config.toml`
4. Built-in defaults

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `TOWAFLOW_HOME` | `~/.towaflow` | Directory holding `config.toml`, `towaflow.db`, `daemon.json`, and `daemon.log`. |
| `TOWAFLOW_LAUNCH_TOKEN` | Generated on startup | Optional launch token used for the initial browser sign-in URL. Never stored on disk or passed to Agent/Workflow processes. |
| `TOWAFLOW_WEB_UI_DIR` | Bundled Web UI | Optional path to a custom static Web UI directory (must exist and contain `index.html`). Overrides `ui.directory` in `config.toml`. |

## `config.toml`

Run `towaflow init` to generate a commented template with the four supported sections: `[daemon]`, `[security]`, `[logging]`, and `[ui]`. Comment out optional keys with `#` to keep them disabled (leaving an empty string `""` or empty array `[]` uncommented causes a startup error).

```toml
[daemon]
host = "127.0.0.1"
port = 8765
allowed_hosts = ["localhost", "127.0.0.1", "[::1]"]
# allow_from = ["192.168.1.0/24"]
# proxy_from = ["127.0.0.1", "::1"]
# tls_cert = "cert.pem"
# tls_key = "key.pem"

[security]
session_lifetime_hours = 12
session_idle_minutes = 60
env_policy = "allowlist"
# pass_env = ["OPENAI_API_KEY"]

[logging]
level = "INFO"
max_file_mib = 20
backup_count = 5

[ui]
enabled = true
# directory = "web"
# allowed_origins = ["http://localhost:5173"]
```

## Daemon settings (`[daemon]`)

| Key | Default | Description |
|---|---|---|
| `host` | `"127.0.0.1"` | IP address or hostname to bind to. |
| `port` | `8765` | TCP port (`0`–`65535`; `0` picks a free port). |
| `allowed_hosts` | `["localhost", "127.0.0.1", "[::1]"]` | Allowed `Host` header values (`name` allows any port; `name:port` pins one port). |
| `allow_from` | commented out | IPv4/IPv6 addresses or CIDRs allowed to connect. When commented out, any client IP can connect. |
| `proxy_from` | commented out | Trusted reverse-proxy addresses/CIDRs for `X-Forwarded-Proto`. When `allow_from` is also set on a non-loopback listener, every `allow_from` entry must be inside `proxy_from`. |
| `tls_cert` | commented out | Path to a PEM certificate (must be paired with `tls_key`). |
| `tls_key` | commented out | Path to a PEM private key (must be paired with `tls_cert`). |

Relative paths in `config.toml` are resolved relative to `$TOWAFLOW_HOME` (without `~` or environment variable expansion).

## Security settings (`[security]`)

| Key | Default | Description |
|---|---|---|
| `session_lifetime_hours` | `12` | Maximum browser session lifetime in hours (`1`–`720`). |
| `session_idle_minutes` | `60` | Idle session timeout in minutes (`5`–`1440`). |
| `env_policy` | `"allowlist"` | `"allowlist"` passes standard OS/locale variables plus `pass_env`; `"inherit"` passes the Daemon's environment to Agent/Workflow subprocesses. |
| `pass_env` | commented out | Environment variable names (such as `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`) passed to subprocesses when `env_policy = "allowlist"`. |

`TOWAFLOW_LAUNCH_TOKEN` is always withheld from Agent and Workflow subprocesses.

## Logging settings

Applies to `$TOWAFLOW_HOME/daemon.log`:

| Key | Default | Description |
|---|---|---|
| `level` | `"INFO"` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |
| `max_file_mib` | `20` | Maximum size per log file in MiB (`1`–`1024`). |
| `backup_count` | `5` | Number of rotated log files to keep (`0`–`100`; `0` disables rotation). |

Tokens, session cookies, authorization headers, and TLS private keys are never written to `daemon.log`.

## UI settings (`[ui]`)

| Key | Default | Description |
|---|---|---|
| `enabled` | `true` | Set to `false` to run the Daemon in API-only mode without serving the Web UI. |
| `directory` | commented out | Custom static Web UI directory (overridden by `TOWAFLOW_WEB_UI_DIR`). |
| `allowed_origins` | commented out | Explicit `http://` or `https://` origins allowed to call the API from another origin (no wildcards `*` or trailing slashes). |

## Job execution artifacts

Each Job writes its execution summary and Workflow output under the Workspace work directory:

```text
{work_directory}/.towaflow/logs/{workspace_name}/{job_number}/
├── workflow.log
└── summary.json
```

When a Docker-mode Workspace has no `work_directory` configured, Job logs and summaries fall back to `$TOWAFLOW_HOME`:

```text
$TOWAFLOW_HOME/workspaces/{workspace_name}/logs/{job_number}/
├── workflow.log
└── summary.json
```

- `workflow.log`: Console output of the Workflow command (if one ran), split every 10 MiB (`workflow.log.1`, …) as needed.
- `summary.json`: Job metadata, final state, timestamps, duration, and exit codes.
- Agent conversations are stored in the Database and viewable in [Run History](run-history.md) (there is no separate `agent.log`).

Add `.towaflow/` to your project's `.gitignore` if you do not want Job logs tracked by Git.
