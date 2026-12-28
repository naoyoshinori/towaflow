import { resolveInitialPreset } from "../../core/presets.js";
import { MAX_INSTRUCTION_ROWS, normalizeInstructionRows } from "./chat-drafts.js";

// Pure agent tool / config / preset / instruction-template helpers shared by chat-composer.js and chat-controls.js.

export const agentConfigNames = (a) => (a?.type === "acp" ? (a.config?.configs ? a.config.configs.map((c) => c.name) : (a.config_names || [])) : []);

// Every Tool, an ACP Tool once per Config, then (None). `current` is { tool, config } ("" for none); `onPick(tool, config)`
// gets "" for (None) and "" as the config of a Tool without Configs. A Tool that is no longer registered stays as the chosen one.
export function toolMenuItems({ agents, current, onPick }) {
  const items = [];
  for (const a of agents || []) {
    const baseName = a.display_name || a.name;
    const names = agentConfigNames(a);
    if (names.length) {
      for (const c of names) items.push({ text: `${baseName} ${c}`, current: a.name === current.tool && c === current.config, onclick: () => onPick(a.name, c) });
    } else {
      items.push({ text: baseName, current: a.name === current.tool, onclick: () => onPick(a.name, "") });
    }
  }
  if (current.tool && !(agents || []).some((a) => a.name === current.tool)) items.push({ text: current.tool, current: true, onclick: () => {} });
  items.push({ text: "No Agent", dividerBefore: items.length > 0, current: !current.tool, onclick: () => onPick("", "") });
  return items;
}

// The Configs of one Tool, for a Chat whose Tool is already in use.
export const configMenuItems = ({ baseName, names, current, onPick }) =>
  names.map((c) => ({ text: `${baseName} ${c}`, current: c === current, onclick: () => onPick(c) }));

// The Instruction items a Chat can use: those the Presets point at, then the other Instruction/Preset Knowledge items.
export function buildTemplates(presets, knowledgeRes) {
  const templates = [];
  const seen = new Set();
  for (const p of presets || []) {
    for (const pk of p.prompt_knowledges || []) {
      if (pk && !seen.has(pk.id)) {
        seen.add(pk.id);
        templates.push({
          title: pk.title || `Knowledge #${pk.id}`,
          content: typeof pk.content === "string" && pk.content.trim() ? pk.content.trim() : null,
          knowledgeId: pk.id,
        });
      }
    }
  }
  for (const item of knowledgeRes?.items || []) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    templates.push({
      title: item.title || `Knowledge #${item.id}`,
      content: null,
      knowledgeId: item.id,
    });
  }
  return templates;
}

export const templateForKnowledgeId = (templates, id) => {
  const found = (templates || []).find((t) => t.knowledgeId === id);
  return found ? { ...found } : null;
};

export const presetInstructionRows = (preset, templates) => {
  const links = preset?.prompt_knowledges || [];
  if (!links.length) return [];
  return links.slice(0, MAX_INSTRUCTION_ROWS).map((pk) => (
    templateForKnowledgeId(templates, pk.id) || {
      title: pk.title || `Knowledge #${pk.id}`,
      content: typeof pk.content === "string" && pk.content.trim() ? pk.content.trim() : null,
      knowledgeId: pk.id,
    }
  ));
};

/**
 * Resolve the effective agent tool, config list, active config, and display text.
 * @param {{
 *   agents: any[] | null,
 *   toolName?: string,
 *   toolRef?: { name?: string, display_name?: string, status?: string } | null,
 *   configName?: string | null,
 * }} opts
 */
export function resolveToolConfigState({ agents, toolName = "", toolRef = null, configName = "" }) {
  const tool = toolRef ? (toolRef.status === "ok" ? toolRef.name : "") : (toolName || "");
  const found = tool ? (agents?.find((a) => a.name === tool) || null) : null;
  let baseName;
  if (toolRef) {
    baseName = toolRef.status === "missing"
      ? `Missing Agent (${toolRef.name})`
      : (toolRef.display_name || toolRef.name);
  } else {
    baseName = tool ? (found?.display_name || tool) : "No Agent";
  }
  const names = agentConfigNames(found);
  const config = names.length
    ? (configName && names.includes(configName) ? configName : names[0])
    : "";
  return { tool, found, baseName, names, config, text: names.length ? `${baseName} ${config}` : baseName };
}

/**
 * Resolve the initial composer state for the New Chat screen.
 * Priority:
 *   1. Incoming cross-screen draft (`draft`, including optional preset).
 *   2. Persisted browser selection (`saved` from `readNewChatPrefs`).
 *   3. First visit: `"Chat"` preset if present (applying its Agent/Config/Instructions),
 *      otherwise No Agent (never implicitly falling back to `agents[0]` or `workspace.last_agent_tool`).
 *
 * @param {{
 *   draft?: { text?: string, presetId?: number | null, agentToolName?: string | null } | null,
 *   saved?: { text?: string, presetId?: number | null, agentToolName?: string, agentConfigName?: string, instructions?: any[] } | null,
 *   agents?: any[] | null,
 *   presets?: any[],
 *   templates?: any[],
 * }} [opts]
 */
export function resolveNewChatInitialState({ draft = null, saved = null, agents = null, presets = [], templates = [] } = {}) {
  const presetList = Array.isArray(presets) ? presets : [];
  const isKnownAgent = (name) => Boolean(name && (!agents || agents.some((a) => a.name === name)));

  let agent = "";
  let initialRows = [];
  let initialPresetId = null;
  let preferredConfig = null;
  let initialText = "";

  if (draft) {
    if (draft.text) initialText = draft.text;
    if (isKnownAgent(draft.agentToolName)) agent = draft.agentToolName;
    const activePreset = resolveInitialPreset(presetList, draft.presetId);
    if (activePreset) {
      initialPresetId = activePreset.id;
      if (activePreset.agent_tool?.status === "ok" && isKnownAgent(activePreset.agent_tool.name)) {
        agent = activePreset.agent_tool.name;
      } else {
        agent = "";
      }
      initialRows = presetInstructionRows(activePreset, templates);
      preferredConfig = activePreset.agent_config_name || null;
    }
  } else if (saved) {
    const savedPreset = typeof saved.presetId === "number"
      ? (presetList.find((p) => p.id === saved.presetId) || null)
      : null;
    initialPresetId = savedPreset ? savedPreset.id : null;
    if (saved.agentToolName === "") agent = "";
    else if (isKnownAgent(saved.agentToolName)) agent = saved.agentToolName;
    const savedRows = Array.isArray(saved.instructions) ? normalizeInstructionRows(saved.instructions) : [];
    if (savedRows.length) initialRows = savedRows;
    else if (savedPreset) initialRows = presetInstructionRows(savedPreset, templates);
    preferredConfig = saved.agentConfigName || null;
    if (typeof saved.text === "string") initialText = saved.text;
  } else {
    const chatPreset = presetList.find((p) => p.name === "Chat") || null;
    if (chatPreset) {
      initialPresetId = chatPreset.id;
      initialRows = presetInstructionRows(chatPreset, templates);
      if (chatPreset.agent_tool?.status === "ok" && isKnownAgent(chatPreset.agent_tool.name)) {
        agent = chatPreset.agent_tool.name;
        preferredConfig = chatPreset.agent_config_name || null;
      }
    }
  }

  const names = agentConfigNames(agent ? (agents?.find((a) => a.name === agent) || null) : null);
  const agentConfigName = names.length
    ? (preferredConfig && names.includes(preferredConfig) ? preferredConfig : names[0])
    : "";

  return {
    agent,
    agentConfigName,
    initialRows,
    initialPresetId,
    initialText,
  };
}

// The Tool Config text of a Job: the Agent and Config of the Preset it runs with (its own, else its Queue's), worded as in a Chat.
/**
 * @param {any} job
 * @param {any} queue
 * @param {import("../../../../../../docs/generated/api-v1.d.ts").PresetResponse[]} presets
 * @returns {string}
 */
export function jobToolConfigText(job, queue, presets) {
  const ref = job?.preset || queue?.preset;
  const preset = ref ? (presets || []).find((p) => p.id === ref.id) : null;
  if (!preset?.agent_tool) return "No Agent";
  const base = preset.agent_tool.display_name || preset.agent_tool.name;
  return preset.agent_config_name ? `${base} ${preset.agent_config_name}` : base;
}
