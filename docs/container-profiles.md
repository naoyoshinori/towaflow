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

When a new TowaFlow Database is initialized, it seeds two editable Container Profiles using the official `ghcr.io/naoyoshinori/towaflow-antigravity:0.1` image:

- **`Antigravity (Isolated)`** (`towaflow-antigravity`): runs in `/home/towaflow` with `~/.gemini` and `~/.config/antigravity` mounted and no host Workspace bind mount (used by the seeded `Default` Workspace, which requires no `work_directory`).
- **`Antigravity (Mounted)`** (`towaflow-antigravity-mount`): mounts `${TOWAFLOW_WORK_DIR}` into `/workspace` and sets `working_dir: /workspace` (requires the Workspace to configure a `work_directory`).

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
      volumes:
        - "${TOWAFLOW_WORK_DIR}:/workspace"
        - ~/.gemini:/home/towaflow/.gemini
        - ~/.config/antigravity:/home/towaflow/.config/antigravity
  ```

- **Isolated mode (`work_directory` optional):** Omit `${TOWAFLOW_WORK_DIR}` and `${TOWAFLOW_WORK_DIR_NAME}` (as in `towaflow-antigravity`). Docker-mode Chats, Agent probes, and Jobs/Workflows can run even when the Workspace has no `work_directory` configured (Job logs and artifacts fall back to `$TOWAFLOW_HOME/workspaces/<workspace_name>/logs/<job_number>/`). If a profile references `${TOWAFLOW_WORK_DIR}` or `${TOWAFLOW_WORK_DIR_NAME}` on a Workspace without `work_directory`, TowaFlow reports a `no_work_directory` configuration warning and refuses to launch with a validation error.
- **Linux UID mapping:** Official images run as non-root `USER towaflow` (UID/GID `1000`, owning `/home/towaflow` and `/workspace`). On Linux hosts where your user UID is not `1000` and you bind-mount `${TOWAFLOW_WORK_DIR}`, set `user: "<uid>:<gid>"` explicitly in `compose_yaml` if write access to the host directory is needed (`towaflow-runner` automatically falls back to a writable temporary `$HOME` when the mapped UID has no writable home directory).

Bind mounts targeting `$TOWAFLOW_HOME` (directly or via `${TOWAFLOW_WORK_DIR}`) are rejected statically.

## Standard Images and Custom Images

TowaFlow publishes multi-architecture (`linux/amd64`, `linux/arm64`) public GHCR images from [`naoyoshinori/towaflow-images`](https://github.com/naoyoshinori/towaflow-images):

- **`ghcr.io/naoyoshinori/towaflow-base:0.1`** — `node:26-trixie-slim` with Python 3.13, `uv`, `tsc`, `git`, `gh`, `ripgrep`, `jq`, Playwright Chromium, and `towaflow-runner` (`USER towaflow`, `WORKDIR /home/towaflow`, `/workspace` pre-created).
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

## Persistent Credentials and Volumes

Each Docker-mode Workspace runs a resident Docker Compose project (`towaflow-ws-<workspace_id>`) that starts on demand (`docker compose up -d`) and is torn down with `docker compose down --timeout 5 --remove-orphans` (never `-v`) when explicitly destroyed, when Workspace/Profile container settings change, or when the Daemon shuts down. Ephemeral runs (probes and Queue directory overrides) use isolated one-off `run --rm` projects. To persist provider authentication or CLI session state across recreations and ephemeral runs, either bind-mount a host directory or declare a named volume with an explicit fixed `name:` or `external: true`.

## Testing Profiles and Workspace Connections

- **Test profile** (**Settings → App → Container Profiles**): runs `docker compose config`, warns about fixed host `ports:` bindings that could conflict across concurrent Chats, pulls missing images (`--policy missing`), and verifies the `towaflow-runner` handshake (`runner.hello`).
- **Test Agent Connection** (**Settings → App → Workspaces**, `admin` only): probes a specific ACP Agent Tool inside the selected Execution Mode and Container Profile (with `TOWAFLOW_WORK_DIR` and `TOWAFLOW_WORK_DIR_NAME` set when the Workspace has a `work_directory`) before saving.

See [Container Isolation](design/container-isolation.md) and [Runner Protocol](design/runner-protocol.md) for full technical specifications.
