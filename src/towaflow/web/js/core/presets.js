import { listPresets } from "./api-client.js";
import { agentsRoute, navigate } from "./router.js";
import { onSessionClear } from "./state.js";

/**
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").PresetResponse} PresetResponse
 */

/** @type {PresetResponse[] | null} */
let cachedPresets = null;

/**
 * @param {{ fresh?: boolean }} [opts]
 * @returns {Promise<PresetResponse[]>}
 */
export async function loadPresets({ fresh = false } = {}) {
  if (!fresh && cachedPresets) return cachedPresets;
  try {
    cachedPresets = await listPresets();
    return cachedPresets;
  } catch (_) {
    return cachedPresets || [];
  }
}

export function invalidatePresetsCache() {
  cachedPresets = null;
}

onSessionClear(invalidatePresetsCache);

/**
 * Resolve an explicitly requested preset by ID.
 * @param {PresetResponse[]} presets
 * @param {number | null | undefined} [explicitPresetId]
 * @returns {PresetResponse | null}
 */
export function resolveInitialPreset(presets, explicitPresetId = undefined) {
  if (!Array.isArray(presets) || !presets.length) return null;
  if (typeof explicitPresetId === "number") {
    return presets.find((p) => p.id === explicitPresetId) || null;
  }
  return null;
}

export function newChatPresetMenuItems(presets, onPick, { onNewPreset = null } = {}) {
  const list = Array.isArray(presets) ? presets : [];
  return [
    ...list.map((p) => ({
      text: p.name,
      onclick: () => onPick(p),
    })),
    {
      text: "New Preset",
      dividerBefore: list.length > 0,
      onclick: () => {
        onNewPreset?.();
        navigate(agentsRoute("presets", "new"));
      },
    },
  ];
}
