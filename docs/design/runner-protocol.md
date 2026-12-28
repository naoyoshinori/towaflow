# TowaFlow Runner Protocol (`towaflow-runner`)

This document specifies the CLI contract and stdio JSON-RPC 2.0 protocol between the Host TowaFlow Daemon and the in-container `towaflow-runner` runtime. Keeping the protocol language-agnostic allows non-Python runner implementations to interoperate with the same Host Daemon.

## CLI Contract

Every container image used with a TowaFlow `ContainerProfile` must provide `towaflow-runner` on `PATH` with these subcommands:

| Command | Behavior |
| --- | --- |
| `towaflow-runner` | Starts the stdio JSON-RPC 2.0 runner worker (stdin/stdout carry protocol frames; stderr is reserved for diagnostics). |
| `towaflow-runner mcp` | Starts the stdio MCP server exposing TowaFlow Task and Knowledge tools, connecting to the container-local proxy via `TOWAFLOW_TURN_URL` and `TOWAFLOW_TURN_TOKEN`. |
| `towaflow-runner --version` | Prints `towaflow-runner <semver> (protocol <int>)` to stdout and exits with status `0`. |

## Transport Framing & Protocol Version

- **Encoding**: UTF-8, one JSON object per line (`\n`-delimited, no pretty-printing).
- **Protocol**: JSON-RPC 2.0 (`"jsonrpc": "2.0"`), current protocol version: `1`.
- **Bidirectional request IDs**:
  - Host → Runner requests use integer IDs (`1, 2, 3, ...`).
  - Runner → Host reverse requests (`mcp.request`) use string IDs prefixed with `"r:"` (e.g. `"r:1"`) so ID namespaces never collide.
- **Diagnostics**: Non-JSON diagnostic output must be written exclusively to `stderr`, never `stdout`.
- **Handshake**: The Host always sends `runner.hello` first. If `protocol_version` is incompatible, the Host closes stdin and tears down the container with a version-mismatch error.

## Host → Runner Methods

### `runner.hello`

Handshake verifying compatibility and live container working directory.

Request:
```json
{"jsonrpc": "2.0", "id": 1, "method": "runner.hello", "params": {"host_version": "0.1.0", "protocol_version": 1}}
```

Response:
```json
{"jsonrpc": "2.0", "id": 1, "result": {"protocol_version": 1, "runner_version": "0.1.0", "cwd": "/home/towaflow", "capabilities": {"acp": true, "mcp_proxy": true}}}
```

`cwd` is the runner's `os.getcwd()` (from the image `WORKDIR` or `compose.yaml` `working_dir`), required to be an absolute POSIX path. The Host adopts it as `runtime_cwd` for `acp.start`, ACP session calls, and container-mode permission rules.

### `acp.start`

Starts the ACP CLI in its own POSIX process group, optionally starts the container-local MCP HTTP proxy (`127.0.0.1:<ephemeral_port>`), and returns the `mcp_servers` entry for ACP `session/new` / `resume` / `load`.

Request:
```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "method": "acp.start",
  "params": {
    "argv": ["agy", "--acp"],
    "cwd": "/workspace",
    "mcp_enabled": true
  }
}
```

Response:
```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "result": {
    "pid": 42,
    "cwd": "/workspace",
    "mcp_servers": [
      {
        "name": "towaflow",
        "command": "towaflow-runner",
        "args": ["mcp"],
        "env": [
          {"name": "TOWAFLOW_TURN_URL", "value": "http://127.0.0.1:41235"},
          {"name": "TOWAFLOW_TURN_TOKEN", "value": "<container-local-secret>"}
        ]
      }
    ]
  }
}
```

Notes:
- `cwd` is optional; when omitted or `null`, `towaflow-runner` defaults to its `os.getcwd()`.
- `<container-local-secret>` is generated ephemerally inside `towaflow-runner` purely for the container-local HTTP proxy; it is never a Host Daemon secret.
- When `mcp_enabled` is `false`, `mcp_servers` is `[]` and no local HTTP proxy is started.
- If `HOME` is unset or non-writable (e.g. custom unmapped UID), `towaflow-runner` creates and exports `/tmp/towaflow-home-<uid>` before spawning the ACP CLI.

### `acp.send`

Writes one raw ACP JSON-RPC 2.0 object to the ACP CLI's stdin.

```json
{"jsonrpc": "2.0", "id": 3, "method": "acp.send", "params": {"message": {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}}}
```
```json
{"jsonrpc": "2.0", "id": 3, "result": {"ok": true}}
```

### `acp.descendants`

Returns live non-zombie descendant PIDs of the ACP CLI (`pids`) and non-MCP external descendants (`external_pids`, excluding `towaflow-runner mcp`).

```json
{"jsonrpc": "2.0", "id": 4, "method": "acp.descendants", "params": {}}
```
```json
{"jsonrpc": "2.0", "id": 4, "result": {"pids": [55, 56], "external_pids": [56]}}
```

### `acp.stop`

Gracefully stops the ACP CLI (closing stdin, waiting up to `grace_sec`, then sending `SIGTERM` / `SIGKILL` to its process group and descendants) and shuts down the local MCP proxy.

```json
{"jsonrpc": "2.0", "id": 5, "method": "acp.stop", "params": {"grace_sec": 2.0}}
```
```json
{"jsonrpc": "2.0", "id": 5, "result": {"exit_code": 0}}
```

## Runner → Host Notifications

- **`acp.message`**: Forwards one parsed JSON-RPC 2.0 object from ACP CLI stdout: `{"jsonrpc": "2.0", "method": "acp.message", "params": {"message": {...}}}`.
- **`acp.stderr`**: Streams UTF-8 stderr chunks for diagnostic tail capture: `{"jsonrpc": "2.0", "method": "acp.stderr", "params": {"text": "..."}}`.
- **`acp.eof`**: Sent once when ACP CLI stdout closes: `{"jsonrpc": "2.0", "method": "acp.eof", "params": {"exit_code": 0}}`.

## Runner → Host Reverse Request (`mcp.request`)

When `towaflow-runner mcp` calls the container-local proxy (`/api/v1/agent-turn/...`), the proxy validates the container-local bearer token and relays the request over stdio:

Request (Runner → Host):
```json
{"jsonrpc": "2.0", "id": "r:1", "method": "mcp.request", "params": {"method": "GET", "path": "/tasks", "body": null}}
```

Response (Host → Runner):
```json
{"jsonrpc": "2.0", "id": "r:1", "result": {"status": 200, "body": {"version": 1, "content": "..."}}}
```

Security invariants:
- `path` is parsed via `urlsplit(path)` and restricted to allowed `/api/v1/agent-turn` subpaths (`/tasks`, `/tasks/<int>`, `/knowledge`, `/knowledge/<int>`).
- The Host authorizes the call solely against the `SessionGrant` bound to that stdio channel; idle or out-of-turn calls return `status: 401`.
- Payloads are capped at `256 KiB`.

## Error Codes

| Code | Meaning |
| --- | --- |
| `-32600` | Invalid JSON-RPC request |
| `-32601` | Unknown method |
| `-32602` | Invalid parameters |
| `-32001` | Incompatible `protocol_version` |
| `-32002` | ACP executable not found or failed to start |
| `-32003` | ACP process is not running |
| `-32004` | Local MCP proxy error |

## Related Documents

- [Container Isolation](container-isolation.md)
- [Agents & MCP](agents.md)
