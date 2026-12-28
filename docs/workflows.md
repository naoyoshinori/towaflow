# Workflows

A Workflow is a command that runs automatically after a Job's Agent finishes successfully—for example, to run tests, linters, or CI checks against the changes.

Workflows belong to a Workspace and are selected per Queue in **Settings → Current workspace → Queues** (when Background automation is enabled; see [General Settings](settings.md#general)). Any user with `viewer` access to the Workspace can see the Workflows list (Display name, Name, and Type); viewing a Workflow's command/options or creating, editing, and deleting Workflows requires the `user` or `admin` role in that Workspace (see [Personal Access Tokens](api-tokens.md)). Changes are recorded in the [Security Log](security-log.md).

## Register and manage Workflows

Open **Settings → Current workspace → Workflows** to search, sort, or manage Workflows:

- Select **New** to register a Workflow.
- Select a row's edit (pencil) icon to open and update an existing Workflow.
- Select a row's delete (trash) icon to remove a Workflow.

| Setting | Description |
| --- | --- |
| Display name | Name shown in the UI. |
| Name | Unique identifier within the Workspace using lowercase letters, numbers, and hyphens (cannot be changed after creation). |
| Type | Currently `command`. |
| Command | Executable to run (must be available where TowaFlow runs). |
| Options | Arguments separated by spaces or new lines. Use quotes to keep a value containing spaces as a single argument (no shell expansion, pipes, or redirection). |
| Timeout (seconds) | Positive integer maximum runtime before timeout (default `3600`). |

You can use `{{ work_directory }}` in **Options** to pass the Job's effective work directory (the Queue's work directory, or the Workspace's when unset). The form displays a **Resulting command** preview of how TowaFlow parses **Command** and **Options** so you can catch syntax issues such as unclosed quotes before saving.

### Example: act

[act](https://nektosact.com/usage/index.html) runs GitHub Actions workflows locally:

| Setting | Value |
| --- | --- |
| Display name | `act` |
| Name | `act` |
| Type | `command` |
| Command | `act` |
| Options | `push -W .github/workflows/checks.yml` |

Workflows run non-interactively using TowaFlow's environment; export any required secrets (such as `GITHUB_TOKEN`) before starting TowaFlow, or pass them via `--secret-file`.

## Workflow execution and results

When a Job's Agent finishes successfully, its assigned Workflow runs in the Job's effective work directory (if the Agent fails or is cancelled, the Workflow does not run):

- If the Workflow exits with code `0`, the Job is marked **Completed**.
- If the Workflow exits non-zero, times out, or cannot start, the Job is marked **Failed**.
- If the Queue is cancelled while the Workflow is running, the Job is marked **Cancelled**.
- If no Workflow is assigned, the Job completes as soon as the Agent finishes.

Inspect Workflow output in the **Workflow log** tab of [Run History](run-history.md). For log file paths on disk, see [Job execution artifacts](configuration.md#job-execution-artifacts).

## Deleting a Workflow

Select a Workflow row's delete (trash) icon and confirm the prompt to delete it. Deleting a Workflow does not clear existing Queue selections—affected Queues show `Missing (<name>)` in **Settings → Current workspace → Queues**, and the next Job will stop with a configuration error until the Queue is updated.
