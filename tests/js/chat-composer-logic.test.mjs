// Pure unit tests for screens/chat/chat-composer-logic.js and pure helpers in core/presets.js.

import test from "node:test";
import assert from "node:assert/strict";

import {
  agentConfigNames,
  buildTemplates,
  configMenuItems,
  jobToolConfigText,
  presetInstructionRows,
  resolveNewChatInitialState,
  resolveToolConfigState,
  templateForKnowledgeId,
  toolMenuItems,
} from "../../src/towaflow/web/js/screens/chat/chat-composer-logic.js";
import {
  newChatPresetMenuItems,
  resolveInitialPreset,
} from "../../src/towaflow/web/js/core/presets.js";

test("agentConfigNames extracts ACP configs from config.configs or config_names and ignores command agents", () => {
  assert.deepEqual(
    agentConfigNames({ type: "acp", config: { configs: [{ name: "fast" }, { name: "deep" }] }, config_names: ["old"] }),
    ["fast", "deep"],
  );
  assert.deepEqual(agentConfigNames({ type: "acp", config_names: ["default"] }), ["default"]);
  assert.deepEqual(agentConfigNames({ type: "acp" }), []);
  assert.deepEqual(agentConfigNames({ type: "command", config_names: ["ignored"] }), []);
  assert.deepEqual(agentConfigNames(null), []);
});

test("resolveToolConfigState handles ok/missing toolRef, unknown config fallback, and No Agent", () => {
  const agents = [
    { name: "claude", display_name: "Claude", type: "acp", config_names: ["sonnet", "opus"] },
    { name: "cmd", display_name: "Shell", type: "command" },
  ];

  assert.deepEqual(
    resolveToolConfigState({ agents, toolName: "claude", configName: "opus" }),
    {
      tool: "claude",
      found: agents[0],
      baseName: "Claude",
      names: ["sonnet", "opus"],
      config: "opus",
      text: "Claude opus",
    },
  );

  // Unknown configName falls back to the first available config.
  const fallback = resolveToolConfigState({ agents, toolName: "claude", configName: "deleted-model" });
  assert.equal(fallback.config, "sonnet");
  assert.equal(fallback.text, "Claude sonnet");

  // Missing toolRef displays Missing Agent and clears active tool/config.
  const missing = resolveToolConfigState({
    agents,
    toolRef: { name: "gone-agent", status: "missing" },
    configName: "sonnet",
  });
  assert.equal(missing.tool, "");
  assert.equal(missing.baseName, "Missing Agent (gone-agent)");
  assert.equal(missing.config, "");
  assert.equal(missing.text, "Missing Agent (gone-agent)");

  // Empty toolName resolves to No Agent.
  const none = resolveToolConfigState({ agents, toolName: "" });
  assert.equal(none.baseName, "No Agent");
  assert.equal(none.text, "No Agent");
});

test("toolMenuItems and configMenuItems expand ACP configs, preserve missing current tool, and wire callbacks", () => {
  const picked = [];
  const agents = [
    { name: "claude", display_name: "Claude", type: "acp", config_names: ["sonnet", "opus"] },
    { name: "shell", display_name: "Shell", type: "command" },
  ];
  const items = toolMenuItems({
    agents,
    current: { tool: "retired-agent", config: "" },
    onPick: (t, c) => picked.push([t, c]),
  });

  assert.deepEqual(
    items.map((i) => [i.text, Boolean(i.current), Boolean(i.dividerBefore)]),
    [
      ["Claude sonnet", false, false],
      ["Claude opus", false, false],
      ["Shell", false, false],
      ["retired-agent", true, false],
      ["No Agent", false, true],
    ],
  );
  items[1].onclick();
  items[2].onclick();
  items[4].onclick();
  assert.deepEqual(picked, [["claude", "opus"], ["shell", ""], ["", ""]]);

  const emptyItems = toolMenuItems({ agents: [], current: { tool: "", config: "" }, onPick: () => {} });
  assert.equal(emptyItems.length, 1);
  assert.equal(emptyItems[0].text, "No Agent");
  assert.equal(emptyItems[0].dividerBefore, false);
  assert.equal(emptyItems[0].current, true);

  const cfgPicked = [];
  const cfgs = configMenuItems({
    baseName: "Claude",
    names: ["sonnet", "opus"],
    current: "opus",
    onPick: (c) => cfgPicked.push(c),
  });
  assert.deepEqual(cfgs.map((c) => [c.text, c.current]), [["Claude sonnet", false], ["Claude opus", true]]);
  cfgs[0].onclick();
  assert.deepEqual(cfgPicked, ["sonnet"]);
});

test("buildTemplates, templateForKnowledgeId, and presetInstructionRows deduplicate and cap at MAX_INSTRUCTION_ROWS", () => {
  const presets = [
    {
      id: 1,
      prompt_knowledges: [
        { id: 10, title: "Style", content: "  Use English  " },
        { id: 11, title: "", content: "   " },
      ],
    },
  ];
  const knowledgeRes = {
    items: [
      { id: 10, title: "Duplicate ignored" },
      { id: 12, title: "Security" },
    ],
  };

  const templates = buildTemplates(presets, knowledgeRes);
  assert.deepEqual(templates, [
    { title: "Style", content: "Use English", knowledgeId: 10 },
    { title: "Knowledge #11", content: null, knowledgeId: 11 },
    { title: "Security", content: null, knowledgeId: 12 },
  ]);

  // templateForKnowledgeId returns a shallow copy so caller edits do not mutate the template list.
  const copy = templateForKnowledgeId(templates, 10);
  assert.deepEqual(copy, { title: "Style", content: "Use English", knowledgeId: 10 });
  copy.title = "Mutated";
  assert.equal(templates[0].title, "Style");
  assert.equal(templateForKnowledgeId(templates, 999), null);

  // presetInstructionRows caps at MAX_INSTRUCTION_ROWS (3) and falls back when a link is absent from templates.
  const rows = presetInstructionRows(
    {
      prompt_knowledges: [
        { id: 10, title: "Style" },
        { id: 20, title: "Extra", content: "  body  " },
        { id: 12, title: "Security" },
        { id: 30, title: "Fourth dropped" },
      ],
    },
    templates,
  );
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map((r) => [r.knowledgeId, r.content]), [
    [10, "Use English"],
    [20, "body"],
    [12, null],
  ]);
});

test("jobToolConfigText prefers job preset over queue preset and falls back to No Agent", () => {
  const presets = [
    { id: 1, agent_tool: { name: "claude", display_name: "Claude" }, agent_config_name: "opus" },
    { id: 2, agent_tool: { name: "shell" }, agent_config_name: "" },
    { id: 3, agent_tool: null, agent_config_name: "" },
  ];
  assert.equal(jobToolConfigText({ preset: { id: 1 } }, { preset: { id: 2 } }, presets), "Claude opus");
  assert.equal(jobToolConfigText({}, { preset: { id: 2 } }, presets), "shell");
  assert.equal(jobToolConfigText({ preset: { id: 3 } }, {}, presets), "No Agent");
  assert.equal(jobToolConfigText({}, {}, presets), "No Agent");
});

test("resolveInitialPreset and newChatPresetMenuItems handle explicit IDs and empty/non-empty lists", () => {
  const presets = [
    { id: 1, name: "Default" },
    { id: 2, name: "Review" },
  ];
  assert.equal(resolveInitialPreset(presets, 2)?.name, "Review");
  assert.equal(resolveInitialPreset(presets, 99), null);
  assert.equal(resolveInitialPreset(presets), null);
  assert.equal(resolveInitialPreset([], 1), null);

  const picked = [];
  const items = newChatPresetMenuItems(presets, (p) => picked.push(p.id));
  assert.deepEqual(items.map((i) => [i.text, Boolean(i.dividerBefore)]), [
    ["Default", false],
    ["Review", false],
    ["New Preset", true],
  ]);
  items[1].onclick();
  assert.deepEqual(picked, [2]);

  const emptyMenu = newChatPresetMenuItems([], () => {});
  assert.equal(emptyMenu.length, 1);
  assert.equal(emptyMenu[0].text, "New Preset");
  assert.equal(emptyMenu[0].dividerBefore, false);
});

test("resolveNewChatInitialState prioritizes draft > saved > Chat preset > No Agent (no agents[0] fallback)", () => {
  const agents = [
    {
      name: "antigravity-cli",
      display_name: "Antigravity CLI",
      type: "acp",
      config_names: ["Gemini Neon High", "Gemini Helium Medium"],
    },
    { name: "echo-agent", display_name: "Echo", type: "command" },
  ];
  const chatPreset = {
    id: 1,
    name: "Chat",
    agent_tool: { name: "antigravity-cli", display_name: "Antigravity CLI", status: "ok" },
    agent_config_name: "Gemini Helium Medium",
    prompt_knowledges: [{ id: 10, title: "Chat Instructions", content: "Be helpful." }],
  };
  const reviewPreset = {
    id: 2,
    name: "Task Review",
    agent_tool: { name: "echo-agent", display_name: "Echo", status: "ok" },
    agent_config_name: null,
    prompt_knowledges: [{ id: 11, title: "Task Review Instructions", content: "Review carefully." }],
  };
  const instructionOnlyPreset = {
    id: 3,
    name: "Chat",
    agent_tool: null,
    agent_config_name: null,
    prompt_knowledges: [{ id: 10, title: "Chat Instructions", content: "Be helpful." }],
  };
  const templates = buildTemplates([chatPreset, reviewPreset], null);

  // 1. First visit (no draft, no saved): picks "Chat" preset with its agent, config, and instructions.
  const firstVisit = resolveNewChatInitialState({
    agents,
    presets: [chatPreset, reviewPreset],
    templates,
  });
  assert.equal(firstVisit.initialPresetId, 1);
  assert.equal(firstVisit.agent, "antigravity-cli");
  assert.equal(firstVisit.agentConfigName, "Gemini Helium Medium");
  assert.deepEqual(firstVisit.initialRows.map((r) => r.title), ["Chat Instructions"]);
  assert.equal(firstVisit.initialText, "");

  // 2. First visit when "Chat" preset has no valid agent tool -> selects Chat preset & instructions, No Agent (NOT agents[0]).
  const chatPresetNoAgent = resolveNewChatInitialState({
    agents,
    presets: [instructionOnlyPreset],
    templates,
  });
  assert.equal(chatPresetNoAgent.initialPresetId, 3);
  assert.equal(chatPresetNoAgent.agent, "");
  assert.equal(chatPresetNoAgent.agentConfigName, "");
  assert.deepEqual(chatPresetNoAgent.initialRows.map((r) => r.title), ["Chat Instructions"]);

  // 3. First visit when no "Chat" preset exists -> No Agent (never falls back to agents[0] or other presets).
  const noChatPreset = resolveNewChatInitialState({
    agents,
    presets: [reviewPreset],
    templates,
  });
  assert.equal(noChatPreset.initialPresetId, null);
  assert.equal(noChatPreset.agent, "");
  assert.equal(noChatPreset.agentConfigName, "");
  assert.deepEqual(noChatPreset.initialRows, []);

  // 4. Saved browser prefs override first-visit default, including explicit No Agent.
  const savedNoAgent = resolveNewChatInitialState({
    saved: { text: "wip", presetId: null, agentToolName: "", agentConfigName: "", instructions: [] },
    agents,
    presets: [chatPreset, reviewPreset],
    templates,
  });
  assert.equal(savedNoAgent.initialPresetId, null);
  assert.equal(savedNoAgent.agent, "");
  assert.equal(savedNoAgent.agentConfigName, "");
  assert.equal(savedNoAgent.initialText, "wip");
  assert.deepEqual(savedNoAgent.initialRows, []);

  // 5. Saved browser prefs referencing a deleted agent fall back to No Agent (not agents[0]).
  const savedDeletedAgent = resolveNewChatInitialState({
    saved: { text: "", presetId: null, agentToolName: "gone-agent", agentConfigName: "fast", instructions: [] },
    agents,
    presets: [chatPreset],
    templates,
  });
  assert.equal(savedDeletedAgent.agent, "");
  assert.equal(savedDeletedAgent.agentConfigName, "");

  // 6. Incoming draft takes highest priority over saved prefs and Chat preset.
  const fromDraft = resolveNewChatInitialState({
    draft: { text: "Review task #1", presetId: 2, agentToolName: "echo-agent" },
    saved: { text: "ignored", presetId: 1, agentToolName: "antigravity-cli", agentConfigName: "Gemini Neon High" },
    agents,
    presets: [chatPreset, reviewPreset],
    templates,
  });
  assert.equal(fromDraft.initialPresetId, 2);
  assert.equal(fromDraft.agent, "echo-agent");
  assert.equal(fromDraft.agentConfigName, "");
  assert.equal(fromDraft.initialText, "Review task #1");
  assert.deepEqual(fromDraft.initialRows.map((r) => r.title), ["Task Review Instructions"]);
});
