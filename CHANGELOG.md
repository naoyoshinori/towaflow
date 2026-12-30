# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project aims to follow [Semantic Versioning](https://semver.org/).

## [0.1.1]

### Changed

- **Container Profiles:** Switched the seeded `towaflow-antigravity` profile and Web UI template from host `~/.gemini` / `~/.config/antigravity` bind mounts to a unified fixed-name Docker volume (`towaflow-agent-home:/home/towaflow`), removing the Windows `user: "0:0"` workaround and adding `ipc: host` / `shm_size: "1gb"` for Playwright Chromium stability.
- **Documentation:** Added Docker `Volumes & Operations` and `Authentication` (API keys and first-time OAuth volume login) guidance to `README.md` and `docs/container-profiles.md`, and updated references to `/etc/agent-env.md`.

## [0.1.0]

Initial public release of TowaFlow.

### Added

- **Workspaces & Local Control Plane:** Local-first FastAPI daemon, SQLite persistence (`SCHEMA_VERSION = 1`), CLI (`towaflow init`, `start`, `stop`, `status`, `logs`, `doctor`, `workspace`, `task`, `queue`, `mcp`), and built-in Web UI with real-time SSE updates.
- **Interactive Chats & Tasks:** Multi-turn Agent conversations with live streaming output, tool-call logs, interactive permission and question cards, Task creation and revision history, and one-click execution or review in a new Chat.
- **Knowledge & Agent Presets:** System-wide library for reusable Notes, Instructions, Task templates, and Preset prompts with revision snapshots, archiving, and one-click Agent Presets combining an Agent Tool, session config, and up to 3 Instructions.
- **Queues, Jobs & Workflows:** Sequential background Job queues per Workspace with Task snapshots, pause/retry/delete controls, post-Agent verification Workflows, automatic background-process follow-ups, and Run History inspection.
- **Agent Adapters & Built-in MCP Server:** Support for both ACP (`acp`) and Command (`command`) Agent Tools, per-Workspace `AGENTS.md` editing, scoped `Allow always` permission rules, and a stdio MCP server exposing Task, Knowledge, and interactive request tools (`towaflow mcp`).
- **Docker Container Isolation:** Editable [Container Profiles](docs/container-profiles.md) backed by Docker Compose, resident Workspace containers, ephemeral probes, and the `towaflow-runner` stdio tunnel (using `towaflow-runtime` and official GHCR images from `towaflow-images`).
- **Security & Operations:** Startup launch tokens, scoped Personal Access Tokens (`viewer` / `user` / `admin`), secret redaction in logs, Security Log auditing, and runtime concurrency/timeout controls.
