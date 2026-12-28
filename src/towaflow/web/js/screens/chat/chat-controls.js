import {
  configMenuItems,
  presetInstructionRows,
  resolveToolConfigState,
  toolMenuItems,
} from "./chat-composer-logic.js";
import { presetMenuItems } from "./chat-composer.js";

export { resolveToolConfigState };

// Shared Agent Tool / Config / Preset / Instruction-row controller used by both newChatView and chatView.



/**
 * Create a shared preset / instruction-rows / tool-config controller bound to a Chat composer.
 * @param {{
 *   composer: any,
 *   getAgents: () => any[] | null,
 *   getPresets: () => any[],
 *   getTemplates: () => any[],
 *   getToolState: () => { tool: string, baseName: string, names: string[], config: string, text: string },
 *   allowToolChange: () => boolean,
 *   allowPreset: () => boolean,
 *   isDisabled?: () => boolean,
 *   isInstructionsVisible?: () => boolean,
 *   initialRows?: any[],
 *   initialPresetId?: number | null,
 *   onSelectTool: (tool: string, config: string) => void,
 *   onSelectConfig?: (config: string) => void,
 *   onApplyPresetTool: (preset: any) => void,
 *   onPersist?: (state: { rows: any[], presetId: number | null }) => void,
 *   onAfterPaint?: () => void,
 * }} opts
 */
export function createChatAgentControls(opts) {
  const {
    composer,
    getAgents,
    getPresets,
    getTemplates,
    getToolState,
    allowToolChange,
    allowPreset,
    isDisabled = () => false,
    isInstructionsVisible = () => true,
    initialRows = [],
    initialPresetId = null,
    onSelectTool,
    onSelectConfig,
    onApplyPresetTool,
    onPersist = () => {},
    onAfterPaint = () => {},
  } = opts;

  let instructionRows = initialRows;
  let selectedPresetId = initialPresetId;

  const paintLabels = () => {
    const presets = getPresets();
    const currentPreset = allowPreset() && selectedPresetId
      ? (presets.find((p) => p.id === selectedPresetId) || null)
      : null;
    composer.setLabels({
      toolConfig: getToolState().text,
      preset: currentPreset?.name || "Preset",
    });
  };

  const paint = (resetExpanded = false) => {
    paintLabels();
    composer.setInstructions({
      visible: isInstructionsVisible(),
      rows: instructionRows,
      disabled: isDisabled(),
      resetExpanded,
      onChange: (rows, { manual = false, silent = false } = {}) => {
        instructionRows = rows;
        if (manual) selectedPresetId = null;
        onPersist({ rows: instructionRows, presetId: selectedPresetId });
        if (silent) paintLabels();
        else paint();
      },
    });
    onAfterPaint();
  };

  const applyPreset = (preset) => {
    if (!preset) {
      selectedPresetId = null;
      onPersist({ rows: instructionRows, presetId: selectedPresetId });
      paint();
      return;
    }
    selectedPresetId = preset.id;
    instructionRows = presetInstructionRows(preset, getTemplates());
    onPersist({ rows: instructionRows, presetId: selectedPresetId });
    onApplyPresetTool(preset);
  };

  const toolConfigMenu = () => {
    const { tool, baseName, names, config } = getToolState();
    if (!allowToolChange()) {
      return configMenuItems({
        baseName,
        names,
        current: config,
        onPick: (nextConfig) => { onSelectConfig?.(nextConfig); },
      });
    }
    return toolMenuItems({
      agents: getAgents(),
      current: { tool, config },
      onPick: (name, cfg) => {
        selectedPresetId = null;
        onSelectTool(name, cfg);
      },
    });
  };

  const presetMenu = () => presetMenuItems({
    presets: getPresets(),
    selectedId: selectedPresetId,
    onPick: applyPreset,
  });

  return {
    paint,
    paintLabels,
    applyPreset,
    toolConfigMenu,
    presetMenu,
    getRows: () => instructionRows,
    setRows: (rows) => { instructionRows = rows; },
    getPresetId: () => selectedPresetId,
    setPresetId: (id) => { selectedPresetId = id; },
    resetAfterSend: () => {
      instructionRows = [];
      selectedPresetId = null;
      paint(true);
    },
  };
}
