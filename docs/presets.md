# Presets

Presets turn a recurring setup—an [Agent Tool](agent-tools.md), an optional ACP Session config, and up to 3 reusable instructions from [Knowledge](knowledge.md)—into a one-click shortcut. Instead of picking an Agent and attaching the same instructions every time, create a Preset for each kind of work (implementation, task review, artifact review, quick Q&A) and call it in one step.

Open **Agents › Presets** from the left panel to manage Presets (requires the `user` or `admin` role). Drag rows to reorder them—the same order appears in Preset menus across the app.

![Presets list](img/presets.png)

## Create or edit a Preset

Select **New** (or the edit icon on an existing row) to open the Preset form.

- **Name**: The label shown in Preset menus.
- **Agent**: Pick an [Agent Tool](agent-tools.md) and ACP Session config, or leave it as **No Agent** for an instruction-only Preset.
- **Instructions**: Select **+ Add instruction** to pick up to 3 **Instruction** or **Preset** items from [Knowledge](knowledge.md) via the **Select instructions** modal. Expand any attached row to preview its Markdown, or remove it when no longer needed.

## Built-in Presets

On initial setup, TowaFlow includes four built-in Presets paired with their built-in Knowledge instructions (see [Knowledge](knowledge.md)):

- **Chat** — General interactive discussion and problem solving.
- **Task** — Implementing or carrying out a Task in the Workspace.
- **Task Review** — Reviewing a Task's scope and acceptance criteria before running it.
- **Artifact Review** — Reviewing finished work against a Task.

These built-in Presets start with no Agent assigned. After registering an [Agent Tool](agent-tools.md), edit them to bind your preferred Agent and Config so they are ready to use.

## Where Presets are used

- **Chats**: Pick a Preset in the **New Chat** composer to pre-fill the Agent, Config, and instructions before sending.
- **Tasks and Knowledge**: Choose **New Chat ▸** from a Task or Knowledge card's **⋯** menu to start a Chat with that Preset applied.
- **Queues** *(Background automation)*: Assign a Preset as a Queue's default for background Jobs (see [Queues and Jobs](queue-and-jobs.md)).

## Deleting referenced items

If you delete an Agent Tool or Knowledge item referenced by a Preset, the Preset remains intact and only that slot is cleared.
