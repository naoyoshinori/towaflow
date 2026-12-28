# App Settings & Archive

## General

**Settings → App → General** holds TowaFlow's UI preferences. Any authenticated user (`viewer` and above) can view them; changing them requires the `user` or `admin` role (see [Personal Access Tokens](api-tokens.md)).

- **Language**: Choose English or Japanese (stored as a preference; screens are currently displayed in English).
- **Background automation** *(default: off)*: Controls whether background automation screens are shown in the Web UI.
  - **Off**: Focuses on working one Task at a time through Chats, hiding **Queues**, **Workflows**, **Run History**, Task-to-Queue actions, and Queue Preset configuration warnings. Tasks run directly via **New Chat** (see [Tasks](tasks.md#run-a-task-in-a-new-chat)).
  - **On**: Enables **Queues**, **Jobs**, **Workflows**, and **Run History** for automated background execution (see [Queues and Jobs](queue-and-jobs.md)).

Toggling **Background automation** only changes what the Web UI displays—existing Queues, Jobs, and Run History are preserved, and the CLI works the same either way. Select **Save** to apply changes immediately across open screens.

## Runtime

**Settings → App → Runtime** configures installation-wide execution limits for Chats and background commands. Viewing or changing these settings requires the `admin` role.

| Setting | Range | Default | Description |
| --- | --- | --- | --- |
| Max concurrent runs | `1`–`10` | `4` | Maximum number of Chats and Queues running at the same time across TowaFlow. |
| Background wait timeout (seconds) | `1`–`86400` | `3600` | Maximum time to wait for background Job commands to finish before timing out. |

Select **Save** to apply changes or **Reset to defaults** to restore defaults. Changes apply to subsequent runs and are recorded in the [Security Log](security-log.md).

## Archive

Archiving hides finished or inactive items from active lists without deleting their history. Open **Settings → Data → Archive** to browse, search, restore, or permanently delete archived items (`viewer`+ to view; `user` or `admin` to unarchive or delete).

Switch tabs to browse archived **Chats** and **Tasks** (in the current Workspace) or archived **Knowledge**, **Notes**, and **Workspaces** (shared across TowaFlow):

- **Inspect**: Select any archived Chat, Task, Knowledge item, or Note to review it.
- **Unarchive**: Return an item to its active list. Sending a new message in an archived Chat also unarchives it automatically.
- **Delete**: Permanently remove an archived Chat, Task, Knowledge item, or Note (cannot be undone). Archived Workspaces can be unarchived here.
