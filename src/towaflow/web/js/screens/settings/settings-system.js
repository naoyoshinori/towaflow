import { can } from "../../core/state.js";
import { archiveContent } from "./settings-archive.js";
import { auditContent } from "./settings-audit.js";
import { containerProfilesContent } from "./settings-container-profiles.js";
import { preferencesContent, runtimeSettingsContent } from "./settings-preferences.js";
import { tokensContent } from "./settings-tokens.js";
import { workspacesContent } from "./settings-workspaces.js";

export const SETTINGS_PAGES = [  // [key, label, minimum role that opens it (null: everybody)]
  ["general", "General", "viewer"],
  ["runtime", "Runtime", "admin"],
  ["workspaces", "Workspaces", "viewer"],
  ["container-profiles", "Container Profiles", "viewer"],
  ["archive", "Archive", "viewer"],
  ["tokens", "Personal access tokens", "admin"],
  ["audit", "Security log", "admin"],
];

export const settingsPagesFor = () => SETTINGS_PAGES.filter(([, , permission]) =>
  !permission || can(permission, null));

export async function systemSettingsContent(host, page, itemId = null) {
  const pages = settingsPagesFor();
  if (!pages.length) return;
  if (!pages.some(([key]) => key === page)) page = pages[0][0];
  if (page === "general") return preferencesContent(host);
  if (page === "runtime") return runtimeSettingsContent(host);
  if (page === "archive") return archiveContent(host);
  if (page === "workspaces") return workspacesContent(host, itemId);
  if (page === "container-profiles") return containerProfilesContent(host, itemId);
  if (page === "tokens") return tokensContent(host, itemId);
  if (page === "audit") return auditContent(host, itemId);
}
