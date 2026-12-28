# TowaFlow Documentation

## User Guide

Documentation for installing, configuring, and using TowaFlow.

### Setup & CLI

- [CLI](cli.md) — Start and manage TowaFlow, import Tasks, and operate a Queue from the terminal.
- [Configuration](configuration.md) — Configure `config.toml`, environment variables, networking, and logs.

### Core Features

- [Workspaces](workspaces.md) — Register project directories, choose Host or Docker execution mode, and switch between projects.
- [Chats](chats.md) — Collaborate with an Agent, attach instructions, inspect tool calls, and create Tasks.
- [Tasks](tasks.md) — Manage Tasks, start Chats from them, and save them as reusable templates.
- [Knowledge and Notes](knowledge.md) — Shared library of reusable instructions, task templates, preset prompts, and notes.
- Agents
  - [Agent Tools](agent-tools.md) — Register ACP and Command Agent runtimes and session configs.
  - [Presets](presets.md) — Combine an Agent Tool, Config, and up to 3 Knowledge instructions into a shortcut.
  - [Instructions (AGENTS.md)](instructions.md) — View and edit project-wide `AGENTS.md` guidelines in your Workspace directory.
  - [Permissions](permissions.md) — Review and revoke saved `Allow always` rules for ACP Agents in each Workspace.

### Background Automation

- [Queues and Jobs](queue-and-jobs.md) — Run multiple Tasks sequentially in the background with pause/retry support.
- [Workflows](workflows.md) — Run tests, linters, or CI commands automatically after each Job's Agent finishes.
- [Run History](run-history.md) — Review finished Jobs, Agent transcripts, and Workflow logs.

### App Settings & Security

- [App Settings & Archive](settings.md) — Language, Background automation toggle, Runtime concurrency/timeout limits, and Archive management.
- [Container Profiles](container-profiles.md) — Docker Compose environments for isolated ACP Agent execution (`admin`).
- [Personal Access Tokens](api-tokens.md) — Issue and revoke scoped API tokens (`viewer` / `user` / `admin`).
- [Security Log](security-log.md) — Review recorded security and administrative events (`admin`).

## Developer Guide

Documentation for developing, testing, and maintaining TowaFlow. See [CONTRIBUTING.md](../CONTRIBUTING.md) for local setup, test commands, and contribution guidelines.

### Architecture & Design

- [Architecture & Domain Model](design/architecture.md)
- [Database Design](design/database.md)
- [Web API & Realtime Events](design/web-api.md)
- [Validation & Limits](design/validation.md)
- [Security](design/security.md)
- [Execution Model & Notifications](design/execution-model.md)
- [Agents & MCP](design/agents.md)
- [Container Isolation](design/container-isolation.md)
- [Runner Protocol](design/runner-protocol.md)
- [Testing Architecture & Policy](design/testing.md)

### Generated References

- [OpenAPI v1 Document](generated/openapi-v1.json)
- [TypeScript API Definitions](generated/api-v1.d.ts)
- [Web API v1 Reference](generated/web-api-v1.md)
- [Database Schema v1](generated/schema-v1.md)
