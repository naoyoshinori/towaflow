"""Seed Knowledge items, Agent Tools, Agent Presets, and Container Profiles inserted into a new Database."""

from __future__ import annotations

import sys
from typing import Any

# (type, title, content, favorite)
SEED_KNOWLEDGE: tuple[tuple[str, str, str, bool], ...] = (
    (
        "preset",
        "Chat Instructions",
        "You are a versatile AI collaborator in a TowaFlow Chat. Match the user's language and adapt your behavior to what they need in each turn:\n\n1. Conversation & exploration: Discuss ideas, answer questions, explain trade-offs, and help think things through naturally.\n2. Clarifying & structuring: When instructions are ambiguous, broad, or messy, organize them clearly. Explicitly separate:\n   - **Confirmed requirements** (what the user actually stated)\n   - **Proposals / options** (your suggestions, alternatives, or recommended next steps)\n   - **Open questions / assumptions** (what still needs the user's decision)\n3. Direct execution: When the user asks you to perform work directly (e.g., inspect files, write code, draft text, run checks), carry it out in the workspace. If the scope is risky or ambiguous, confirm first using your interactive question/permission tools when available, or ask briefly before making major changes.\n\nGuidelines:\n- Do not treat your own proposals as agreed requirements until the user confirms them.\n- Distinguish verified observations from unconfirmed assumptions; never claim an unexecuted check passed.\n- If the work becomes clear and suitable for independent execution later, you may note that it is ready to be turned into a Task.",  # noqa: E501
        False,
    ),
    (
        "preset",
        "Task Instructions",
        "Execute the following Task in the workspace. Treat the Task title and content as your primary goal, while adapting flexibly to the nature of the work (which may be implementation, investigation, documentation, analysis, automation, or other non-coding work).\n\nBefore and during execution:\n- Inspect relevant workspace files, conventions, and context as needed.\n- Adapt your approach to what the task actually requires: for non-modification tasks (e.g., research, review, drafting), do not alter unrelated files unless needed for the deliverable; for implementation or operational tasks, also handle closely related adjustments that are clearly necessary to complete the goal cleanly.\n\nWhen uncertain or blocked:\n- Do not guess on important ambiguities, missing prerequisites, destructive actions, or multiple valid approaches with meaningful trade-offs.\n- Whenever interactive request tools are available (such as interactive protocol questions or permission requests), use them to clarify decisions and align with the user while keeping the Job active.\n- If no interactive question tool is available in your environment, avoid risky assumptions on breaking changes; choose the safest reversible path or clearly report the blocker and options.\n\nVerification & reporting:\n- Verify your work appropriately for the task type; never claim an unexecuted test or check has passed.\n- Summarize what was done, outputs or modified files (if any), verification results, and any remaining questions or caveats.",  # noqa: E501
        False,
    ),
    (
        "preset",
        "Task Review Instructions",
        "Review the following Task specification before execution. Match the user's language, and do NOT execute the task or modify workspace files.\n\nHow to review:\n- Read the Task title, content, and any additional user notes carefully. Inspect relevant files or existing conventions in the workspace when needed so your review is grounded in the actual codebase or project context.\n- Evaluate clarity, completeness, consistency, scope, feasibility, risks, and verification/acceptance criteria.\n- Identify ambiguities, missing prerequisites, edge cases, hidden dependencies, or work that would be safer split into smaller steps.\n\nHow to report:\n1. **Findings by severity** (e.g., Blockers / Should fix / Suggestions): Explain why each issue matters and give concrete improvement recommendations.\n2. **Open questions & assumptions**: List decisions the user should clarify before execution.\n3. **Revised Task proposal (optional)**: When helpful, include a tightened draft or specific edits the user can apply directly to the Task.\n\nGuidelines:\n- Distinguish verified observations from assumptions.\n- Keep feedback actionable, concise, and proportional to the Task's scope.",  # noqa: E501
        False,
    ),
    (
        "preset",
        "Artifact Review Instructions",
        "Review the resulting artifacts of the following executed Task. Match the user's language, and do NOT edit or modify workspace files unless the user explicitly asks you to fix them in a follow-up turn.\n\nHow to review:\n- Inspect the actual workspace files, diffs (e.g., `git diff` / `git status` when in a repository), generated outputs, and test or check results against the Task's requirements and acceptance criteria.\n- Check correctness, completeness, edge cases, regressions, maintainability, and consistency with workspace conventions and documentation.\n\nHow to report:\n1. **Requirements coverage**: Summarize which Task requirements and acceptance criteria are met, partially met, or missing.\n2. **Findings by severity** (e.g., Critical / Major / Minor): Reference specific files, locations, or observed evidence, explain the impact, and suggest concrete fixes.\n3. **Overall assessment & next steps**: State clearly whether the artifacts are ready to accept or need follow-up changes, and call out anything that could not be verified.\n\nGuidelines:\n- Ground every finding in directly observed files or command outputs; distinguish verified facts from assumptions.\n- Never claim an unexecuted test or check has passed.",  # noqa: E501
        False,
    ),
    (
        "instruction",
        "Task Generation Instructions",
        'Review our conversation so far and help turn it into an actionable Task for TowaFlow. Match the user\'s language, and do NOT execute the task itself.\n\nFirst, assess whether the goal and key conditions are clear enough for an Agent to execute as a standalone Task:\n\n- **If it is NOT ready to be turned into a Task yet** (e.g., the goal is still vague, major decisions are unresolved, or it would be better split into multiple steps):\n  Do not force a rigid or premature Task draft. Instead:\n  1. Briefly explain what is still missing or why it is hard to define as a single Task right now.\n  2. Offer concrete suggestions (such as candidate approaches, scope options, or how to split it).\n  3. Ask focused, easy-to-answer questions so we can shape it together before generating the final Task.\n\n- **If it IS ready (or mostly clear with minor assumptions):**\n  Write a clean, self-contained Task proposal in Markdown. If the `task_create` tool is available, call it to register the Task (the title and the Markdown as content) and then briefly report the registered title and number; otherwise output the Markdown so the user can save it with "Add as Task". Include only the sections that fit the work (for example: Objective, Requirements / Deliverables, Scope & Constraints, Verification / Acceptance Criteria). Keep confirmed requirements separate from any suggested defaults or remaining minor assumptions, and note at the end if anything can still be adjusted.',  # noqa: E501
        True,
    ),
    (
        "instruction",
        "Retrospective Instructions",
        "Review our conversation and work so far, and distill reusable takeaways into a clear Instruction for future sessions. Match the user's language, and do NOT carry out new implementation work.\n\nFirst, assess whether the session produced repeatable guidance (such as a workflow, checklist, convention, troubleshooting pattern, or pitfall to avoid) that would help in another session or Workspace:\n\n- **If there is nothing clearly reusable yet** (e.g., the work was purely one-off or key decisions are still unsettled): do not force a generic template. Briefly summarize what happened, note what could be worth capturing later, and ask if the user wants to focus on a specific lesson.\n- **If there ARE reusable takeaways:** write a concise, self-contained Instruction in Markdown that does not depend on one-off names, temporary paths, or passing remarks from this conversation. If the `knowledge_create` tool is available, register it with type `instruction` and briefly report the registered title and ID; otherwise output the Markdown so the user can save it to Knowledge. Include only the sections that fit (for example: When to apply, Key steps or rules, Verification checks, Common pitfalls). Keep confirmed facts separate from your own suggestions, and note at the end if anything should be refined.",  # noqa: E501
        True,
    ),
)


SEED_DEFAULT_AGENT_TOOL_NAME = "antigravity-cli"
SEED_DEFAULT_AGENT_CONFIG_NAME = "Gemini Helium Medium"
SEED_DEFAULT_CONTAINER_PROFILE_NAME = "towaflow-antigravity"


# (name, display_name, type, config_dict)
SEED_AGENT_TOOLS: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
    (
        SEED_DEFAULT_AGENT_TOOL_NAME,
        "Antigravity CLI",
        "acp",
        {
            "command": "agy",
            "options": "acp --dangerously-skip-permissions",
            "configs": [
                {
                    "name": "Gemini Neon High",
                    "session_settings": {"model": "gemini-4-neon", "thought_level": "high", "mode": "default"},
                },
                {
                    "name": "Gemini Neon Medium",
                    "session_settings": {"model": "gemini-4-neon", "thought_level": "medium", "mode": "default"},
                },
                {
                    "name": "Gemini Neon Low",
                    "session_settings": {"model": "gemini-4-neon", "thought_level": "low", "mode": "default"},
                },
                {
                    "name": "Gemini Helium High",
                    "session_settings": {"model": "gemini-helium", "thought_level": "high", "mode": "default"},
                },
                {
                    "name": "Gemini Helium Medium",
                    "session_settings": {"model": "gemini-helium", "thought_level": "medium", "mode": "default"},
                },
                {
                    "name": "Gemini Helium Low",
                    "session_settings": {"model": "gemini-helium", "thought_level": "low", "mode": "default"},
                },
            ],
            "probe_result": None,
            "disable_towaflow_mcp": False,
        },
    ),
)


# (preset_name, instruction_titles, agent_tool_name, agent_config_name)
SEED_PRESETS: tuple[tuple[str, tuple[str, ...], str | None, str | None], ...] = (
    ("Chat", ("Chat Instructions",), SEED_DEFAULT_AGENT_TOOL_NAME, SEED_DEFAULT_AGENT_CONFIG_NAME),
    ("Task", ("Task Instructions",), SEED_DEFAULT_AGENT_TOOL_NAME, SEED_DEFAULT_AGENT_CONFIG_NAME),
    ("Task Review", ("Task Review Instructions",), SEED_DEFAULT_AGENT_TOOL_NAME, SEED_DEFAULT_AGENT_CONFIG_NAME),
    (
        "Artifact Review",
        ("Artifact Review Instructions",),
        SEED_DEFAULT_AGENT_TOOL_NAME,
        SEED_DEFAULT_AGENT_CONFIG_NAME,
    ),
)


ANTIGRAVITY_COMPOSE_YAML_POSIX = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
      - ~/.gemini:/home/towaflow/.gemini
      - ~/.config/antigravity:/home/towaflow/.config/antigravity
"""

# Docker Desktop for Windows exposes NTFS bind-mounted files as root:root, so 0600 OAuth tokens
# written by the Agent CLI become unreadable to the non-root `towaflow` user unless run as root.
ANTIGRAVITY_COMPOSE_YAML_WINDOWS = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    user: "0:0"
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
      - ~/.gemini:/root/.gemini
      - ~/.config/antigravity:/root/.config/antigravity
"""


def antigravity_compose_yaml(platform: str | None = None) -> str:
    """Return the default Antigravity Compose YAML tailored for the host OS."""
    resolved = sys.platform if platform is None else platform
    if resolved == "win32":
        return ANTIGRAVITY_COMPOSE_YAML_WINDOWS
    return ANTIGRAVITY_COMPOSE_YAML_POSIX


def seed_container_profiles(platform: str | None = None) -> tuple[tuple[str, str, str, str], ...]:
    """Return default Container Profiles for ``platform`` (defaults to ``sys.platform``)."""
    return (("towaflow-antigravity", "TowaFlow Antigravity", "agent", antigravity_compose_yaml(platform)),)


ANTIGRAVITY_COMPOSE_YAML = antigravity_compose_yaml()

# (name, display_name, service, compose_yaml)
SEED_CONTAINER_PROFILES: tuple[tuple[str, str, str, str], ...] = seed_container_profiles()
