// Pure authorization and Workspace/path helpers (no DOM or browser storage dependencies).

export const WORKSPACE_KEY = "towaflow.workspace";
export const ROLE_RANK = { viewer: 1, user: 2, admin: 3 };

// Objects of a workspace are addressed by the workspace and their number: /workspaces/<workspace>/tasks/<number>.
export const inWorkspace = (workspace, kind, number, rest = "") =>
  `/workspaces/${encodeURIComponent(workspace)}/${kind}/${encodeURIComponent(number)}${rest}`;

export const taskPath = (t, rest = "") => inWorkspace(t.workspace_name, "tasks", t.number, rest);

export const workspacePath = (workspace) => `/workspaces/${encodeURIComponent(workspace)}`;

export const listPath = (workspace, kind) => `${workspacePath(workspace)}/${kind}`;

export const queuePath = (q, rest = "") => inWorkspace(q.workspace_name, "queues", q.number, rest);

// The role held in a Workspace (null: no access to that Workspace).
export function roleInFor(me, workspace) {
  if (!me || !ROLE_RANK[me.role]) return null;
  if (me.role === "admin" || me.workspaces.includes("*")) return me.role;
  if (workspace && me.workspaces.includes(workspace)) return me.role;
  return null;
}

// Whether the credential holds at least `need` ("viewer", "user", or "admin"), scoped to `workspace` when given.
export function canFor(me, need, workspace = null) {
  if (!me || !ROLE_RANK[need]) return false;
  if (workspace !== null && workspace !== undefined) {
    return (ROLE_RANK[roleInFor(me, workspace)] || 0) >= ROLE_RANK[need];
  }
  return (ROLE_RANK[me.role] || 0) >= ROLE_RANK[need];
}

// Addresses: #/w/<workspace>/<chat|tasks|history|settings|queue>[/<id, number or tab>], #/settings/<page>
export function workspaceUrlFor(currentWorkspace, part, id) {
  const base = `#/w/${encodeURIComponent(currentWorkspace)}/${part}`;
  return id === undefined || id === null ? base : `${base}/${encodeURIComponent(id)}`;
}

// Pick the active Workspace: keep `preferred` if still listed, else "default", else the first visible Workspace.
export function pickWorkspaceName(workspaces, preferred) {
  const wanted = preferred === null || preferred === undefined || preferred === "" ? null : String(preferred);
  if (workspaces.some((p) => p.name === wanted)) return wanted;
  const first = workspaces.find((p) => p.name === "default") || workspaces[0];
  return first ? first.name : null;
}
