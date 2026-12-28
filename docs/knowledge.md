# Knowledge

Knowledge and Notes form a shared library of reusable Markdown across all your Workspaces. Store recurring instructions, task templates, preset prompts, and notes once—then reuse them in [Chats](chats.md), [Tasks](tasks.md), and [Agent Presets](presets.md). Agents can also search, read, create, and update items when asked, while archiving and deletion remain in the Web UI.

Open **Knowledge** or **Notes** from the top of the left panel.

![Knowledge screen](img/knowledge.png)

## What you can store

| Type | Use it for |
|---|---|
| **Instruction** | Reusable instructions or guidelines attached via **+ Add instruction** in [Chats](chats.md#attach-saved-instructions) or in [Agent Presets](presets.md) |
| **Task template** | A reusable task description you can turn into new [Tasks](tasks.md) |
| **Preset** | Built-in or custom instruction prompts used by [Agent Presets](presets.md) |
| **Note** | Findings, checklists, or decisions you want to keep across projects |

In **Knowledge**, tabs switch between **Instruction**, **Task template**, and **Preset**; **Notes** lists **Note** items.

## Create, edit, and organize

Use the search bar to filter items by title or content, select **New** to create an item in the current view, and pin important cards (drag pinned cards to reorder them).

Select any card to open it in Markdown Preview, then switch to **Edit** (or click the title/body) to update it, with **Undo** / **Redo** and one-click copy in the footer.

## Use Knowledge in Chats and Tasks

Open a card's (or modal's) **⋯** menu to put an item straight to work:

- **Add to favorites / Remove from favorites** (**Instruction** and **Preset**): Pin the item directly into the **+ Add instruction** menu in [Chats](chats.md#attach-saved-instructions).
- **New Task** (**Task template**): Create a new, independent [Task](tasks.md) in the current Workspace.
- **New Chat** (**Instruction** and **Preset**): Open a new Chat in the current Workspace with the item's content pre-filled, optionally choosing a [Preset](presets.md).
- **Move to**: Change an item's type—for example, promote a **Note** into an **Instruction** or **Task template**.
- **Make a copy**: Duplicate an item to create a variation.

## Built-in items

TowaFlow ships with six built-in instruction items in Knowledge that you can customize at any time (edits apply automatically to future runs):

- **Preset instructions**: **Chat Instructions**, **Task Instructions**, **Task Review Instructions**, and **Artifact Review Instructions** (paired with the built-in [Presets](presets.md)).
- **Favorited instructions** (ready in **+ Add instruction** in [Chats](chats.md#attach-saved-instructions)): **Task Generation Instructions** (turn a discussion into a Task) and **Retrospective Instructions** (distill session takeaways into a reusable Instruction).

## Archive or delete

From the same **⋯** menu, choose **Archive** to hide an item from the active view (restore or delete it later in [Archive](settings.md#archive)) or **Delete** to remove it permanently.
