import { api } from "../../core/api.js";
import { loadPresets } from "../../core/presets.js";
import { loadDefinitions } from "../settings/settings-definitions.js";

export async function loadInstructionKnowledge() {
  try {
    const res = await api("GET", "/knowledge?type=instruction&archive=active&page_size=200");
    return res?.items || [];
  } catch (_) {
    return [];
  }
}

export async function loadTaskOptions() {
  const [defs, presets, instructions] = await Promise.all([
    loadDefinitions().catch(() => ({ agents: [], workflows: [] })),
    loadPresets().catch(() => []),
    loadInstructionKnowledge(),
  ]);
  return {
    agents: defs.agents || [],
    workflows: defs.workflows || [],
    presets: presets || [],
    instructions: instructions || [],
  };
}

export function agentConfigNames(agent) {
  if (!agent || agent.type !== "acp") return [];
  if (Array.isArray(agent.config_names) && agent.config_names.length) return agent.config_names;
  if (Array.isArray(agent.configs) && agent.configs.length) return agent.configs.map((c) => c.name).filter(Boolean);
  return [];
}
