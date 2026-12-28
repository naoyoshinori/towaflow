# Queues and Jobs

Queues let you line up multiple Tasks and run them one at a time in the background—with pause, retry, and interactive approval when an Agent needs input. Queues and Jobs are available when **Background automation** is enabled (see [General Settings](settings.md#general)).

![Queues screen](img/queue.png)

## Queues

Every new Workspace starts with a default Queue (`towaflow init` assigns the seeded **Task** Preset to the `default` Workspace's initial Queue; additional Queues and newly created Workspaces start without a Preset). Open **Settings → Current workspace → Queues** (requires the `user` or `admin` role) to create additional Queues and configure each Queue's **Name**, default **Agent Preset**, default **Workflow**, and optional **Work directory** (relative paths resolve from the Workspace work directory; leave empty to use the Workspace's directory). Without a Preset on either the Queue or the next Job, starting the Queue is rejected with an error.

A running Queue, the last remaining Queue, or a Queue with waiting Jobs cannot be deleted. Select a Queue in the left panel to view its Jobs, or click its name in the breadcrumb to rename it.

## Manage Jobs in a Queue

Add Tasks to a Queue from [Tasks](tasks.md#add-a-task-to-a-queue). Each Job captures a snapshot of the Task when created and snapshots its resolved Preset and Workflow when it starts, so later Queue changes do not affect already-started Jobs.

On the Queue screen, you can manage waiting Jobs using the row icons:

- **Reorder**: Drag a waiting Job, or use its move up / move down icons.
- **Hold or release**: Pause a waiting Job so the Queue skips it without removing it, or release it back into the waiting list.
- **Remove**: Delete a waiting Job from the Queue (this does not delete its Task).

Running Jobs or Jobs waiting for your reply cannot be reordered, put on hold, or deleted.

## Start or Stop a Queue

Choose **Start** in the Queue footer to run eligible Jobs in order, or **Stop** to cancel the current active Job and stop the Queue.

A Queue stops when:

- **Failed** or **Cancelled**: A new retry copy of the Job is placed at the front of the Queue (clearing the snapshotted Preset and Workflow by default so it re-resolves from the Queue on next start). Review the result, adjust if needed, and **Start** again.
- **Waiting for your reply**: The Agent asked a question or requested permission. Choose **Reply needed** in the Queue footer or open the Job from the running row to respond and resume.
- **Stopped**: Check the reason next to the status (such as a missing Preset, Workflow, or work directory) and fix the setting before starting again.

## Follow a Job

Open a running Job from the Queue (via the chat icon on the row or **Reply needed** in the footer) to follow its progress on the **Job Detail** screen. While a Job is active, free-form message sending is disabled; use **Stop** at the bottom right to cancel the run, or expand the tab bar via the top-right chevron button to switch between the **Task**, **Chat**, and **Workflow log** tabs at any time (for full tab details and post-completion follow-up chats, see [Run History](run-history.md#review-job-details)).

Watch the running Agent's progress on the Job Chat screen:

![Job Chat screen while a Job is running](img/queue-chat.png)

When the Agent pauses for confirmation or clarification, approve/deny permission requests or answer structured/free-text questions directly in the Job Chat screen so execution can continue.

## Task Details

Select any Job in the Queue to view or edit its linked Task using the same Task details view as [Tasks](tasks.md#edit-a-task) (in a modal, or in the right panel on wide screens).

## Notifications

Notifications appear in the bottom-right popup area and in the bell icon at the top right for completed, failed, or cancelled Jobs, Jobs waiting for your reply, stopped Queues, and configuration warnings. Dismiss notifications from the bell panel when resolved.

![The notification panel](img/notifications.png)

> **Authentication tip for Queues & Jobs:** Because Queues run unattended background executions, configure the assigned Agents with provider API keys (such as `GEMINI_API_KEY` or `ANTHROPIC_API_KEY`) rather than interactive consumer OAuth logins.
