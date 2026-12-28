import { backgroundAutomation, currentWorkspace, workspaces } from "../../core/state.js";
import { instructionsContent } from "./settings-instructions.js";
import { permissionsContent } from "./settings-permissions.js";
import { queuesContent } from "./settings-queues.js";
import { workflowsContent } from "./settings-workflows.js";

const ALL_WORKSPACE_TABS = [
  ["instructions", "Instructions (AGENTS.md)"],
  ["permissions", "Permissions"],
  ["queues", "Queues"],
  ["workflows", "Workflows"],
];

// Queues and Workflows are shown only when Background automation is enabled.
export const workspaceTabs = () => ALL_WORKSPACE_TABS.filter(([key]) =>
  backgroundAutomation() || (key !== "queues" && key !== "workflows"));

// Draws one page of the Workspace settings (`host`: the body, `setCrumb`, and `go(page)`).
export async function workspaceSettingsContent(host, tab, itemId = null) {
  const workspace = workspaces.find((p) => p.name === currentWorkspace);
  host.body.replaceChildren();
  if (tab === "instructions") return instructionsContent(host, "workspace");
  if (tab === "permissions") return permissionsContent(host, workspace);
  if (tab === "queues") return queuesContent(host, workspace, itemId);
  if (tab === "workflows") return workflowsContent(host, workspace, itemId);
}
