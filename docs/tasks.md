# Tasks

Tasks let you manage structured units of work in each Workspace—and go further by letting you start a [Chat](chats.md) directly from any Task or save recurring Tasks as reusable templates in [Knowledge](knowledge.md).

## Manage Tasks

![Tasks screen](img/tasks.png)

The Tasks screen lists your Workspace's active Tasks (numbered locally per Workspace). Use the search box and status chips (**To Do**, **In progress**, **Done**) to filter the list, or pin important Tasks to keep them at the top.

### Create a Task

- **From the Tasks screen**: Select **New**, enter a title and Markdown content, and save.
- **From a Chat**: Draft or save a Task from a conversation (see [Chats](chats.md#create-a-task-from-a-chat)).
- **From Knowledge**: Create a Task from a saved **Task template** in [Knowledge](knowledge.md).

### Edit a Task

Select any Task to open its details (in a modal, or in a side panel on wide screens). Switch between **Preview** and **Edit** to update the title, Markdown content, or status, use **Undo** / **Redo**, or open the **⋯** menu to **Go to Chat** (when created from a Chat) or **Make a copy** (creates a fresh **To Do** copy).

## Run a Task in a new Chat

Choose **New Chat** from a Task's details or **⋯** menu to open a new Chat pre-filled with the Task's title and content. You can pick a [Preset](presets.md) directly from the submenu—such as **Task Review** to review the Task itself or **Artifact Review** to review finished work against it. Running a Task in a new Chat does not change its status.

## Reuse a Task as a template

When a Task covers repeatable work, choose **Save as template** from its **⋯** menu (requires the `user` or `admin` role). This saves the Task as a **Task template** in [Knowledge](knowledge.md), so you can create new Tasks from it whenever the same work comes up again.

## Archive or delete a Task

From a Task's **⋯** menu, choose **Archive** to hide it from the active list (restore or delete it later in [Archive](settings.md#archive)) or **Delete** to remove it permanently. Deleting a Task also deletes any waiting Jobs, while finished Jobs remain in [Run History](run-history.md). A Task cannot be deleted while one of its Jobs is running or waiting for your reply.

## Add a Task to a Queue

When Background automation is enabled (see [General Settings](settings.md#general)), you can send a Task to a [Queue](queue-and-jobs.md) for background execution using the row's **Add to Queue** button or **Add to Queue** in its **⋯** menu (with one Queue it adds immediately; with multiple Queues, pick the destination from the popup or submenu). The action is disabled while the Task already has a waiting or running Job. Each Job captures a snapshot of the Task when created and runs with the Queue's **Agent Preset** and **Workflow**.

- Starting a Job moves the Task to **In progress**; completing it (including any Workflow) moves it to **Done**.
- Adding a Task to a Queue does not change its status; failed or cancelled Jobs also leave the status unchanged.
