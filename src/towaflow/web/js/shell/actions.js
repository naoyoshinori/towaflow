// Screen-level actions invoked by the shell (Settings menu/navigation, Chat draft cleanup).
// Registered once by app.js so shell/ never imports screens/ directly.

let actions = {
  openSettingsMenu: (_anchor) => {},
  openWorkspaceSettingsFor: (_workspace, _tab, _itemId = null) => {},
  openSystemSettings: (_page = null, _itemId = null) => {},
  clearChatDraft: (_workspace, _sessionId) => {},
};

/**
 * @param {Partial<typeof actions>} next
 */
export function setShellActions(next) {
  actions = { ...actions, ...next };
}

export const openSettingsMenu = (anchor) => actions.openSettingsMenu(anchor);
export const openWorkspaceSettingsFor = (workspace, tab, itemId = null) => actions.openWorkspaceSettingsFor(workspace, tab, itemId);
export const openSystemSettings = (page = null, itemId = null) => actions.openSystemSettings(page, itemId);
export const clearChatDraftFor = (workspace, sessionId) => actions.clearChatDraft(workspace, sessionId);
