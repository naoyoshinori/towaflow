# TowaFlow

**A local-first orchestration platform for AI coding agents.**

TowaFlow helps you collaborate with AI agents to turn discussions into structured tasks, execute them interactively or in background queues, and reuse what you learn across projects.

![TowaFlow Chat and Tasks](docs/img/chat-tasks.png)

## Requirements

- **Python 3.12+**
- **Docker with Docker Compose v2** *(optional — required for Docker container isolation; used by the default `towaflow-antigravity` profile)*
- **A coding agent CLI** *(ACP or command-line)*:
  - **Verified (ACP):** **Antigravity CLI (`agy`)** — pre-configured by `towaflow init`. Already included in the official `towaflow-antigravity` Docker image, or install it on your host for Host execution mode.
  - **Other agents:** Any other ACP-compatible or command-line agent can be configured under **Agents → Agent Tools**, though only Antigravity CLI is tested and verified.

## Quick start

```bash
pip install towaflow
towaflow init
towaflow start
```

`towaflow start` prints a local URL with a startup token so your browser signs in automatically.

When using the default Docker Container Profile (`towaflow-antigravity`) with OAuth login, sign in once into the shared named volume from your terminal (or forward API keys via `security.pass_env` — see [Container Profiles](docs/container-profiles.md)):

```bash
docker run --rm -it \
  -v towaflow-agent-home:/home/towaflow \
  --entrypoint bash \
  ghcr.io/naoyoshinori/towaflow-antigravity:0.1 \
  -lc "agy login --no-browser"
```

## Key features

- **Chat → Task → Execute:** Explore ideas in Chat, convert the result into a structured Task, and execute it in a clean New Chat with focused context.
- **Queues, Jobs & Workflows:** Line up multiple Tasks in a Queue for sequential background execution, run optional verification Workflows after each Agent run, and inspect transcripts and logs in Run History.
- **Knowledge, Notes & Presets:** Save useful replies as Notes, turn working guidelines into reusable Instructions or Task templates, and bundle Agent + Config + Instructions into one-click Presets.
- **ACP & Built-in MCP:** Works with Agent Client Protocol (ACP) and command-line agents, with tool call logs, interactive permission approvals (`Allow once` / `Allow always`), and built-in MCP tools for Tasks and Knowledge.
- **Optional Docker Isolation:** Switch any Workspace between host execution and Docker Compose container isolation via [Container Profiles](docs/container-profiles.md).
- **Local-first Control Plane:** Single local daemon backed by SQLite, Web UI and CLI sharing the same API, plus scoped API tokens and a redacted Security Log.

## Background automation

Enable **Background automation** in [Settings](docs/settings.md#general) to queue Tasks as sequential Jobs with pause/hold, retry, interactive approval prompts, and post-run Workflows:

![TowaFlow Queue screen](docs/img/queue.png)

## Documentation

See the [Documentation Index](docs/README.md) for the User Guide, CLI reference, configuration, Container Profiles, and developer design docs.

## Security

TowaFlow runs Agents and Workflows on your machine (or inside Docker Compose containers for ACP Agents). Keep important work under version control and review [SECURITY.md](SECURITY.md) before exposing the daemon beyond localhost.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, testing, and contribution guidelines.

## License

MIT — see [LICENSE](LICENSE).
