import { ApiError, api } from "../../core/api.js";
import { confirmDialog, h, toast } from "../../ui/dom.js";
import { createDocCard, renderDocNoticeCard } from "../../ui/doc-card.js";
import { can, currentWorkspace, workspaces } from "../../core/state.js";

// Settings → Instructions (Workspace): reads, edits, and deletes work_directory/AGENTS.md on disk.
const INSTRUCTIONS_INTRO = "Shared instructions for Agents working in this Workspace.";

export async function instructionsContent(host, scope) {
  const body = host.body;
  const workspace = workspaces.find((p) => p.name === currentWorkspace);
  if (scope !== "workspace" || !workspace) return;

  // State A: Work directory is not configured — same 2-tier card with 1-line message and admin link.
  if (!workspace.work_directory) {
    const action = can("admin", null)
      ? h("a", { class: "btn flat small doc-card-empty-action", href: `#/settings/workspaces/${encodeURIComponent(workspace.name)}` }, "Open Workspace settings")
      : null;
    const notice = renderDocNoticeCard({
      icon: "file",
      title: "AGENTS.md",
      message: "Work directory is not configured.",
      action,
    });
    body.replaceChildren(
      h("h1", { class: "sr-only" }, "Instructions"),
      h("p", { class: "meta" }, INSTRUCTIONS_INTRO),
      h("div", { class: "field instruction-field", "data-field": "agents_md" }, notice),
    );
    return;
  }

  let agentsMd = null;
  let agentsMdError = "";
  try {
    agentsMd = await api("GET", `/workspaces/${encodeURIComponent(workspace.name)}/agents-md`);
  } catch (err) {
    agentsMdError = err?.message || "Could not load AGENTS.md.";
  }
  if (!host.alive("instructions")) return;

  if (!agentsMd) {
    const notice = renderDocNoticeCard({
      icon: "file",
      title: "AGENTS.md",
      message: agentsMdError,
    });
    body.replaceChildren(
      h("h1", { class: "sr-only" }, "Instructions"),
      h("p", { class: "meta" }, INSTRUCTIONS_INTRO),
      h("div", { class: "field instruction-field", "data-field": "agents_md" }, notice),
    );
    return;
  }

  const mayChange = can("user", workspace.name);
  const notAllowed = () => h("p", { class: "meta" }, "This credential does not allow changing this.");

  const writeFile = async (value, force) => {
    try {
      const saved = await api("PUT", `/workspaces/${encodeURIComponent(workspace.name)}/agents-md`, {
        content: value,
        expected_sha256: agentsMd.sha256,
        force,
      });
      agentsMd = saved;
      toast("AGENTS.md saved");
      host.go("instructions");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && !force) {
        confirmDialog("Force overwrite AGENTS.md?", () => writeFile(value, true), {
          detail: "AGENTS.md changed on disk since you opened it.",
          ok: "Overwrite",
          tone: "danger",
        });
        return;
      }
      toast(err?.message || "Could not save AGENTS.md", true);
    }
  };

  const removeFile = async (force) => {
    try {
      const params = new URLSearchParams();
      if (agentsMd.sha256) params.set("expected_sha256", agentsMd.sha256);
      if (force) params.set("force", "true");
      const query = params.toString();
      const deleted = await api("DELETE", `/workspaces/${encodeURIComponent(workspace.name)}/agents-md${query ? `?${query}` : ""}`);
      agentsMd = deleted;
      toast("AGENTS.md deleted");
      host.go("instructions");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && !force) {
        confirmDialog("Force delete AGENTS.md?", () => removeFile(true), {
          detail: "This cannot be undone. AGENTS.md changed on disk since you opened it.", ok: "Delete", tone: "danger" });
        return;
      }
      toast(err?.message || "Could not delete AGENTS.md", true);
    }
  };

  const save = (value) => {
    if (agentsMd.exists) {
      confirmDialog("Overwrite AGENTS.md?", () => writeFile(value, false), {
        detail: "This directly modifies AGENTS.md on disk.",
        ok: "Overwrite",
      });
    } else {
      confirmDialog("Create AGENTS.md?", () => writeFile(value, false), {
        detail: "This creates AGENTS.md in the Workspace work directory.",
        ok: "Create",
      });
    }
  };

  const remove = () => {
    confirmDialog("Delete AGENTS.md?", () => removeFile(false), {
      detail: "This cannot be undone. This removes AGENTS.md from disk.", ok: "Delete", tone: "danger" });
  };

  const card = createDocCard({
    icon: "file",
    title: "AGENTS.md",
    content: agentsMd.content || "",
    hasDocument: Boolean(agentsMd.exists),
    mayWrite: mayChange,
    textareaId: "pm-agents-md",
    textareaLabel: "AGENTS.md",
    placeholder: "# Workspace Instructions\n\nAdd coding standards, conventions, or context for Agents working in this Workspace...",
    emptyMessage: "AGENTS.md has not been created yet.",
    emptyActionLabel: "Create AGENTS.md",
    deleteLabel: "Delete AGENTS.md",
    deleteDisabled: () => !agentsMd.exists,
    onDelete: remove,
    onSave: save,
  });

  card.setStatus(h("span", { class: "doc-card-path agents-md-path", "data-testid": "agents-md-path", title: agentsMd.path }, agentsMd.path), null);
  card.paint();

  body.replaceChildren(
    h("h1", { class: "sr-only" }, "Instructions"),
    h("p", { class: "meta" }, INSTRUCTIONS_INTRO),
    h("div", { class: "field instruction-field", "data-field": "agents_md" }, card.el, mayChange ? null : notAllowed()),
  );
}
