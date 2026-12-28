# Agent Tools

Register the AI CLIs you already use—ACP-compatible tools or custom command-line runners—once as **Agent Tools**, and use them across every Workspace in [Chats](chats.md) and [Presets](presets.md). Managing Agent Tools requires the `admin` role.

Open **Agents › Agent Tools** from the left panel to view, filter (**ACP** / **Command**), or add tools.

![Agent Tools list](img/agents.png)

## Register an Agent Tool

Select **New** (or the edit icon on an existing row) to open the Agent Tool form.

TowaFlow supports two Agent types:

- **Agent Client Protocol (ACP)** *(recommended)* — Connects to an interactive Agent CLI over ACP. Supports permission prompts, clarifying questions, live tool logs, and named **Session configs**.
- **Command** — Runs an executable once per turn. Best for non-interactive scripts, quick checks, or custom command integrations.

| Setting | Description |
|---|---|
| **Display name** | Name shown in the UI. |
| **Name** | Unique ID used by TowaFlow (lowercase letters, numbers, hyphens; fixed after creation). |
| **Type** | **Agent Client Protocol (ACP)** or **Command**. |
| **Command** | Executable to launch (must be available where TowaFlow runs). |
| **Options** | Arguments passed to the executable. Check **Resulting command (example values)** at the bottom to verify argument splitting. |

## Agent Client Protocol (ACP)

ACP tools unlock two extra sections in the form:

- **Session configs**: Define one or more named JSON configs (for example, `{"model": "model-name", "thought_level": "high", "mode": "auto"}`) to choose from in [Chats](chats.md) and [Presets](presets.md). Use **+** to add a config and drag rows to reorder them—the top config is used by default. During an ACP Chat, you can switch configs between turns.
- **Connection**: Select **Test connection** to launch the CLI with the current **Command** and **Options** and verify connectivity. Expand **Response JSON** to inspect the capabilities, modes, and configuration options reported by the CLI.

ACP Agents handle their own authentication and sign-in via their CLI; TowaFlow does not sign them in. Register ACP Agents only in Workspaces you trust and review the CLI's own permission mode.

### Example: Antigravity CLI

New Databases pre-register `Antigravity CLI` (`antigravity-cli`) with six Gemini session configs (`Gemini Neon High/Medium/Low` and `Gemini Helium High/Medium/Low`) and wire the seeded Presets to `Gemini Helium Medium`.

| Setting | Value |
|---|---|
| Display name | `Antigravity CLI` |
| Name | `antigravity-cli` |
| Type | `Agent Client Protocol (ACP)` |
| Command | `agy` |
| Options | `acp --dangerously-skip-permissions` |

## Command Agents

Command Agents run non-interactively once per turn with a fixed 5-minute timeout. If a command waits for input, choose **Stop** in Chat or cancel the Job in its Queue.

You can use three template variables in **Options**:

| Variable | Value |
|---|---|
| `{{ work_directory }}` | Effective work directory for the Chat or Job. |
| `{{ session_id }}` | Session ID assigned by TowaFlow. |
| `{{ prompt }}` | Task prompt or Chat message. |

### Example: OpenCode CLI

| Setting | Value |
|---|---|
| Display name | `OpenCode CLI` |
| Name | `opencode-cli` |
| Type | `Command` |
| Command | `opencode` |
| Options | `run --session ses_{{ session_id }} {{ prompt }}` |

## Windows notes

On Windows 10/11, prefer `.exe` executables or an **ACP** tool rather than `.cmd` or `.bat` shims, which run through `cmd.exe` and are subject to shell character and length limits.

## Edit or delete an Agent Tool

Edit any tool from **Agents › Agent Tools** (**Name** cannot be changed after creation). Deleting a tool clears it from any [Presets](presets.md) that reference it; existing Chats or Jobs that point to a deleted tool show a configuration error until updated.
