# Command Line Interface

The Web interface is the primary way to use TowaFlow. Use the `towaflow` CLI to initialize and check your installation, start and stop the Daemon, import Tasks, run a Queue, and inspect the Daemon log. See [Configuration](configuration.md) for environment variables, `config.toml`, and Job log locations.

## Help and version

| Command | Purpose |
|---|---|
| `towaflow --help` | Show commands and global options |
| `towaflow <command> --help` | Show options for one command |
| `towaflow --version` | Print the installed version |

## State directory

`TOWAFLOW_HOME` selects the state directory (default: `~/.towaflow/`):

| Item | Location |
|---|---|
| Database | `$TOWAFLOW_HOME/towaflow.db` |
| Configuration | `$TOWAFLOW_HOME/config.toml` |
| Daemon metadata | `$TOWAFLOW_HOME/daemon.json` |
| Daemon log | `$TOWAFLOW_HOME/daemon.log` |

## Global options

Place global options before the subcommand:

| Option | Purpose |
|---|---|
| `-p NAME` | Workspace `name` (immutable identifier, not display name); required by Task and Queue commands |
| `--json` | Output JSON instead of human-readable tables |
| `--version` | Print the version |
| `--help` | Show help |

```bash
towaflow -p tidepool task list
```

## Exit status

| Status | Meaning |
|---:|---|
| `0` | Success |
| `1` | Operational error (stderr starts with `error:`) |
| `2` | Command-line usage or input error |
| `3` | `towaflow status` found no running Daemon |

## Setup and maintenance

| Command | Purpose |
|---|---|
| `towaflow init` | Create `$TOWAFLOW_HOME`, the Database, and a commented `config.toml` |
| `towaflow doctor` | Verify `config.toml`, the Database file, and SQLite integrity |

`towaflow init` is safe to run again on an existing directory.

## Daemon

| Command | Purpose |
|---|---|
| `towaflow start [-d] [--host ADDR] [--port N]` | Start the Web UI and Daemon (`-d` runs in the background) |
| `towaflow restart` | Restart the Daemon in the background using `config.toml` |
| `towaflow stop` | Stop the running Daemon |
| `towaflow status` | Check whether the Daemon is running |

The default port is `8765`. `--host` and `--port` on `towaflow start` temporarily override `[daemon]` in `config.toml`; `towaflow restart` always reads `config.toml` and current environment variables. Access, proxy, and TLS settings (`allowed_hosts`, `allow_from`, `proxy_from`, `tls_cert`, `tls_key`) are configured in `config.toml`.

Workspace, Task, and Queue commands talk to the running Daemon, so start the Daemon first:

```text
error: daemon is not running; start it with 'towaflow start'
```

## Workspaces

| Command | Purpose |
|---|---|
| `towaflow workspace list [--json]` | List active Workspace names and display names |

## Tasks

| Command | Purpose |
|---|---|
| `towaflow -p NAME task import FILE [--title TITLE]` | Create a To Do Task from a plain-text or Markdown file (`-` reads stdin) |
| `towaflow -p NAME task list [--status STATUS] [--json]` | List Tasks in the Workspace |
| `towaflow -p NAME task show NUMBER [--json]` | Show one Task and its latest Job summary |

Task numbers can be passed as `5` or `TASK#5`. When `--title` is omitted on `task import`, TowaFlow uses the first non-empty line of the file (stripped of Markdown heading/list/emphasis markers, up to 80 characters).

```bash
towaflow -p tidepool task import tasks/archive-ui.md --title "Add archive UI"
cat tasks/archive-ui.md | towaflow -p tidepool task import - --title "Add archive UI"
```

## Queue

When a Workspace has a single Queue, you can manage it from the CLI (Workspaces with multiple Queues are managed in the Web UI):

| Command | Purpose |
|---|---|
| `towaflow -p NAME queue add TASK_NUMBER` | Add a Task to the Queue as a waiting Job |
| `towaflow -p NAME queue remove JOB_NUMBER` | Remove a waiting (`queued` or `on_hold`) Job from the Queue |
| `towaflow -p NAME queue list [--json]` | List unfinished Jobs in Queue order |
| `towaflow -p NAME queue start` | Start the Queue |
| `towaflow -p NAME queue cancel` | Cancel the current Job and stop the Queue |
| `towaflow -p NAME queue status [--json]` | Show Queue state, running Job, and waiting count |

Example workflow:

```bash
towaflow start -d
towaflow -p tidepool task import tasks/archive-ui.md --title "Add archive UI"
towaflow -p tidepool queue add 1
towaflow -p tidepool queue start
towaflow -p tidepool queue status
```

## Daemon logs

| Command | Purpose |
|---|---|
| `towaflow logs [-n N]` | Show recent lines of `$TOWAFLOW_HOME/daemon.log` (default: 100 lines) |

`towaflow logs` works even when the Daemon is stopped. To view Job Workflow logs, open [Run History](run-history.md) in the Web UI.

## Operations only in the Web UI

Use the Web UI for:

- Creating or editing Workspaces, Agents, Presets, Workflows, Knowledge, and Personal Access Tokens
- Interactive Chats and answering Agent permission or question prompts
- Editing, archiving, or deleting Tasks and reordering or moving Jobs across multiple Queues
- Browsing [Run History](run-history.md), [Archive](settings.md#archive), and the [Security Log](security-log.md)

## Internal commands

`towaflow mcp` is TowaFlow's built-in stdio MCP server for Tasks and Knowledge. Agent CLIs launch it automatically during a turn—you do not normally run it directly.
