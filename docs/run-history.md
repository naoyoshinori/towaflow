# Run History

Run History lists finished Jobs in a Workspace when **Background automation** is enabled (see [General Settings](settings.md#general)). Open any Job to inspect its Task snapshot, continue the Agent conversation, or review Workflow logs.

![Run History list](img/run-history.png)

## View finished Jobs

Finished Jobs are listed newest first. Filter by keyword or status (**Completed**, **Failed**, **Cancelled**), and select any row to open its **Job Detail** screen. Returning to Run History preserves your search, filters, and scroll position.

## Review Job details

The **Job Detail** screen is shared between [Queues and Jobs](queue-and-jobs.md#follow-a-job) and Run History, with up to three tabs:

- **Task**: Read-only snapshot of the Task title, Markdown content, and the Preset and Workflow used when the Job ran.
- **Chat**: Full conversation between the Job and its Agent. Once a Job has finished, the composer unlocks so you can send follow-up messages to continue working with the Agent—follow-up turns do not change the Job's status or re-run the Queue or Workflow.
- **Workflow log** *(shown only when a Workflow was configured on the Job)*: Command, exit code, and output from the Workflow (live-tailed while verifying). For log file paths on disk, see [Job execution artifacts](configuration.md#job-execution-artifacts).

Switching between tabs preserves any unsent Chat draft and log scroll position. Use the chevron button at the right end of the tab bar to collapse or expand the tabs.

![Job Workflow log tab in Run History](img/job-workflow-log.png)

## Delete a Job

Select the delete icon at the right end of a row on the Run History list to remove the Job and its conversation (cannot be undone). Deleting a Job does not change its Task or delete its log files on disk.
