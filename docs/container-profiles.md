# Container Profiles

**Settings → App → Container Profiles** manages reusable Docker Compose definitions for running ACP Agents inside isolated containers.

![Container Profiles settings](img/settings-container-profiles.png)

## Overview

Each Container Profile defines:

| Setting | Description |
| --- | --- |
| Display name | Label shown in the UI (editable at any time). |
| Name | Unique immutable identifier (lowercase letters, numbers, hyphens). |
| Service | Docker Compose service name where `towaflow-runner` executes (for example `agent`). |
| Compose YAML | Standard Docker Compose YAML document (up to 64 KiB). |

When a new TowaFlow Database is initialized, it seeds one editable Container Profile using the official `ghcr.io/naoyoshinori/towaflow-antigravity:0.1` image:

- **`TowaFlow Antigravity`** (`towaflow-antigravity`): runs as non-root `towaflow` across Linux, macOS, and Windows with a fixed-name Docker volume (`towaflow-agent-home:/home/towaflow`) for persistent credentials, `ipc: host` and `shm_size: "1gb"` for Playwright Chromium stability, and an optional `${TOWAFLOW_WORK_DIR}:/workspace` mount (automatically skipped when the Workspace has no `work_directory`).

Only `admin` credentials can create, edit, delete, or probe Container Profiles and view their Compose YAML. `viewer` and `user` credentials see only summary metadata (`name`, `display_name`, `service`).

## Compose Delegation, `${TOWAFLOW_WORK_DIR}`, `${TOWAFLOW_WORK_DIR_NAME}`, and Overrides

Working directory, bind mounts, and user identity are controlled by your container image and `compose_yaml`. At launch time, TowaFlow generates a minimal private temporary `override.yaml` targeting `<service>` that injects only:

- `init: true`
- Labels `towaflow.managed=true` and `towaflow.project=<project>`
- Key-only `environment:` forwarding for safe host variables permitted by `security.pass_env` (excluding host-path and internal variables such as `PATH`, `HOME`, `VIRTUAL_ENV`, `PYTHONPATH`, `TOWAFLOW_HOME`, `TOWAFLOW_WORK_DIR`, and `TOWAFLOW_WORK_DIR_NAME`, and never writing secret values into temporary files)

When the Workspace (or Queue override) configures a `work_directory`, TowaFlow sets both `TOWAFLOW_WORK_DIR` (the resolved host path) and `TOWAFLOW_WORK_DIR_NAME` (its directory basename, falling back to `work` if empty) in the `docker compose` CLI subprocess environment:

- **Opt-in host workspace mount:** Include `volumes: ["${TOWAFLOW_WORK_DIR}:/workspace"]` and `working_dir: /workspace` so the ACP Agent starts directly in the mounted folder (and "Allow always" file edit rules apply under that path); `${TOWAFLOW_WORK_DIR_NAME}` is also available if a custom profile wants a dynamic subfolder name:

  ```yaml
  services:
    agent:
      image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
      working_dir: /workspace
      ipc: host
      shm_size: "1gb"
      volumes:
        - "${TOWAFLOW_WORK_DIR}:/workspace"
        - towaflow_home:/home/towaflow

  volumes:
    towaflow_home:
      name: towaflow-agent-home
  ```

- **Isolated mode (`work_directory` optional):** Omit `${TOWAFLOW_WORK_DIR}` and `${TOWAFLOW_WORK_DIR_NAME}` (as in `towaflow-antigravity`). Docker-mode Chats, Agent probes, and Jobs/Workflows can run even when the Workspace has no `work_directory` configured (Job logs and artifacts fall back to `$TOWAFLOW_HOME/workspaces/<workspace_name>/logs/<job_number>/`). If a profile references `${TOWAFLOW_WORK_DIR}` or `${TOWAFLOW_WORK_DIR_NAME}` on a Workspace without `work_directory`, TowaFlow reports a `no_work_directory` configuration warning and refuses to launch with a validation error.
- **Linux UID mapping:** Official images run as non-root `USER towaflow` (UID/GID `1000`, owning `/home/towaflow` and `/workspace`). On Linux hosts where your user UID is not `1000` and you bind-mount `${TOWAFLOW_WORK_DIR}`, set `user: "<uid>:<gid>"` explicitly in `compose_yaml` if write access to the host directory is needed (`towaflow-runner` automatically falls back to a writable temporary `$HOME` when the mapped UID has no writable home directory).

Bind mounts targeting `$TOWAFLOW_HOME` (directly or via `${TOWAFLOW_WORK_DIR}`) are rejected statically.

## Standard Images and Custom Images

TowaFlow publishes multi-architecture (`linux/amd64`, `linux/arm64`) public GHCR images from [`naoyoshinori/towaflow-images`](https://github.com/naoyoshinori/towaflow-images):

- **`ghcr.io/naoyoshinori/towaflow-base:0.1`** — `node:26-trixie-slim` with Python 3.13, `uv`, `tsc`, `git`, `gh`, `ripgrep`, `jq`, Playwright Chromium, `/etc/agent-env.md` (`$AGENT_ENV_DOC`), and `towaflow-runner` (`USER towaflow`, `WORKDIR /home/towaflow`, `/workspace` pre-created).
- **`ghcr.io/naoyoshinori/towaflow-antigravity:0.1`** — `towaflow-base` with the Antigravity CLI (`agy`) preinstalled.

To use another ACP CLI (`claude`, `codex`, `gemini`, etc.), extend `towaflow-base` or install `towaflow-runtime` and `towaflow-runner` into your own Python 3.12+ image:

- **Extend `towaflow-base`:**

  ```dockerfile
  FROM ghcr.io/naoyoshinori/towaflow-base:0.1
  USER root
  # Install your ACP CLI into /usr/local/bin here
  USER towaflow
  ```

- **Install from release wheels (`.whl`) into a custom image:** download `towaflow_runtime-*.whl` and `towaflow_runner-*.whl` from GitHub Releases (verifying `SHA256SUMS.txt`), then install them in your `Dockerfile`:

  ```dockerfile
  FROM python:3.12-slim
  COPY wheels/towaflow_runtime-*.whl wheels/towaflow_runner-*.whl /tmp/wheels/
  RUN pip install --no-cache-dir /tmp/wheels/towaflow_runtime-*.whl /tmp/wheels/towaflow_runner-*.whl \
      && rm -rf /tmp/wheels
  # Install your ACP CLI and project toolchain here
  ```

- **Install from PyPI:** `pip install towaflow-runner` (Python 3.12+, depends only on `towaflow-runtime` and `mcp`).

## Volumes & Operations

Each Docker-mode Workspace runs a resident Docker Compose project (`towaflow-ws-<workspace_id>`) that starts on demand (`docker compose up -d`) and is torn down with `docker compose down --timeout 5 --remove-orphans` (never `-v`) when explicitly destroyed, when Workspace/Profile container settings change, or when the Daemon shuts down. Ephemeral runs (probes and Queue directory overrides) use isolated one-off `run --rm` projects.

- **`/home/towaflow` (fixed-name Docker volume)**: Declare an explicit fixed `name:` (such as `towaflow-agent-home`, used by the seeded profile) or `external: true` so resident Workspaces and ephemeral probes share the same authenticated home directory across Linux, macOS, and Windows without host UID/GID or NTFS permission workarounds.
- **`/workspace` (host bind mount)**: Mounts `${TOWAFLOW_WORK_DIR}` so you can edit and commit files directly from the host.
- **Upgrading base images**: Pull the updated image (`docker pull ghcr.io/naoyoshinori/towaflow-antigravity:0.1`) and recreate the Workspace container; credentials inside `towaflow-agent-home` are preserved.
- **Resetting credentials / home state**: Run `docker volume rm towaflow-agent-home` when no Workspace containers are running (host project directories are untouched).

## Authentication

### API keys

Forward provider API keys from your host environment by adding the variable names to both `security.pass_env` in `config.toml` and `environment:` in your Container Profile Compose YAML (for example `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GH_TOKEN`).

### OAuth / Subscription login (first-time setup)

Because TowaFlow runs `towaflow-runner` non-interactively over stdio, sign in once into the shared named volume from your terminal:

```bash
docker run --rm -it \
  -v towaflow-agent-home:/home/towaflow \
  --entrypoint bash \
  ghcr.io/naoyoshinori/towaflow-antigravity:0.1 \
  -lc "agy login --no-browser"
```

Open the printed URL in your host browser and complete login. Credentials are saved inside `towaflow-agent-home` and reused automatically across Workspaces, probes, and image upgrades.

## Testing Profiles and Workspace Connections

- **Test profile** (**Settings → App → Container Profiles**): runs `docker compose config`, warns about fixed host `ports:` bindings that could conflict across concurrent Chats, pulls missing images (`--policy missing`), and verifies the `towaflow-runner` handshake (`runner.hello`).
- **Test Agent Connection** (**Settings → App → Workspaces**, `admin` only): probes a specific ACP Agent Tool inside the selected Execution Mode and Container Profile (with `TOWAFLOW_WORK_DIR` and `TOWAFLOW_WORK_DIR_NAME` set when the Workspace has a `work_directory`) before saving.

See [Container Isolation](design/container-isolation.md) and [Runner Protocol](design/runner-protocol.md) for full technical specifications.
