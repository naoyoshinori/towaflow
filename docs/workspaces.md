# Workspaces

**Settings → App → Workspaces** lists the Workspaces registered in TowaFlow.

![Workspaces settings](img/settings-workspaces.png)

Select a Workspace to edit it, or choose **New** to add one:

| Setting | Description |
|---|---|
| Display name | Name shown in the UI (editable at any time). |
| Name | Unique identifier used by TowaFlow and the CLI (cannot be changed after creation). |
| Work directory | Directory where Chats and Jobs run. |
| Execution Mode | Whether ACP Agents run directly on the `Host` or inside a `Docker` Compose container (`admin` only). |
| Container Profile | [Container Profile](container-profiles.md) used when Execution Mode is `Docker` (`admin` only). |

A **Work directory** is optional when saving, though TowaFlow warns when it is missing or invalid because Host-mode Chats and Jobs (and Docker Container Profiles referencing `${TOWAFLOW_WORK_DIR}`) require an existing directory to run.

In **Docker** mode, TowaFlow manages one resident container per Workspace (`Stopped` ⇄ `Running`). The container starts automatically on the first Chat or matching Job and is shared across sessions in that Workspace. Administrators can destroy a running container from the Workspaces list when no Agent is running; destroying or reconfiguring a container removes only temporary in-container state (such as `/tmp` or runtime-installed packages) and never deletes files in the host Work directory.

Administrators can also use **Test connection** on a Workspace form to verify an ACP Agent Tool against the currently selected Work directory, Execution Mode, and Container Profile before saving.
