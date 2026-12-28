import { api, apiItems, attempt, isAbort } from "../../core/api.js";
import { tokenState, when } from "../../core/format.js";
import { navigate, subRoute, systemSettingsRoute } from "../../core/router.js";
import { rightActions } from "../../shell/right-panel.js";
import { confirmDialog, h, iconButton, newButton, openDialog, statusPill, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { createListView } from "../../ui/list-view.js";
import { pageHead, renderFormPage } from "../../ui/page-layout.js";

export const ROLES = ["viewer", "user", "admin"];
const ROLE_HELP = {
  viewer: "read-only in allowed Workspaces and shared library",
  user: "work and settings in allowed Workspaces, Knowledge, and Presets",
  admin: "full access to every Workspace, Agent Tools, System settings, Audit, and Tokens",
};

// Format a token's Workspace scope for display.
export const workspacesText = (workspaces) => {
  if (!workspaces?.length) return "None";
  return workspaces.includes("*") ? "Every Workspace" : workspaces.join(", ");
};

export const TOKEN_INTRO = "Tokens for accessing TowaFlow.";

// Blocking modal shown once right after token creation: cannot be closed by clicking outside or pressing Escape.
export function showTokenSecretModal(name, secret, onDone) {
  let copyTimer = 0;
  const copyBtn = h("button", {
    class: "btn",
    type: "button",
    onclick: async () => {
      try {
        if (!navigator.clipboard?.writeText) throw new Error("unavailable");
        await navigator.clipboard.writeText(secret);
        clearTimeout(copyTimer);
        copyBtn.textContent = "Copied";
        copyBtn.classList.add("is-copied");
        copyBtn.dataset.copied = "true";
        copyTimer = window.setTimeout(() => {
          copyBtn.textContent = "Copy";
          copyBtn.classList.remove("is-copied");
          delete copyBtn.dataset.copied;
        }, 1500);
      } catch (_) {
        toast("Could not copy; select it by hand", true);
      }
    },
  }, "Copy");

  const modal = openDialog({
    className: "panel dialog token-secret-modal",
    ariaLabel: `Token ${name}`,
    backdropTestId: "token-secret-modal",
    dismissible: false,
    onClose: () => {
      clearTimeout(copyTimer);
      onDone?.();
    },
  });
  const doneBtn = h("button", { class: "btn primary", type: "button", onclick: modal.close }, "Done");
  modal.dialog.append(
    h("div", { class: "panel-body" },
      h("h3", { class: "confirm-title" }, `Token ${name}`),
      h("p", { class: "confirm-detail" }, "Copy this token now. It will not be shown again, and TowaFlow keeps only a hash of it."),
      h("div", { class: "secret", role: "status" }, h("code", { class: "mono", id: "new-secret", "data-testid": "token-secret" }, secret)),
      h("div", { class: "confirm-actions" }, copyBtn, doneBtn)));
  modal.mount();
  copyBtn.focus();
}

// The details page of one token, with Revoke while active and Delete once revoked or expired.
export function tokenDetails(t, { onRevoked = (_updated) => {}, onDeleted = () => {} } = {}) {
  const state = tokenState(t);
  const row = (caption, value) => h("div", { class: "field" }, h("span", { class: "nm" }, caption), h("span", { class: "field-value" }, value));
  const actionBtn = state === "active"
    ? h("button", {
      type: "button",
      class: "btn danger",
      onclick: () => confirmDialog("Revoke this token?", async () => {
        const updated = await attempt(() => api("POST", `/tokens/${encodeURIComponent(t.name)}/revoke`, {}));
        if (updated !== undefined) {
          toast("Token revoked");
          onRevoked(updated);
        }
      }, { detail: "It stops working at once.", ok: "Revoke", tone: "danger" }),
    }, "Revoke")
    : h("button", {
      type: "button",
      class: "btn danger",
      onclick: () => confirmDialog("Delete this token?", async () => {
        if ((await attempt(() => api("DELETE", `/tokens/${encodeURIComponent(t.name)}`))) !== undefined) {
          toast("Token deleted");
          onDeleted();
        }
      }, { detail: "This removes the token record permanently.", ok: "Delete", tone: "danger" }),
    }, "Delete");
  const el = h("div", { class: "token-details", "data-testid": "token-details" },
    h("div", { class: "field" }, h("span", { class: "nm" }, "Status"), h("span", { class: "field-value" }, statusPill(state))),
    h("div", { class: "field" }, h("span", { class: "nm" }, "Role"), h("span", { class: "field-value" }, t.role)),
    row("Workspaces", workspacesText(t.workspaces)),
    row("Created", when(t.created_at)),
    row("Expires", t.expires_at ? when(t.expires_at) : "Never"),
    t.revoked_at ? row("Revoked", when(t.revoked_at)) : null,
    row("Last used", when(t.last_used)),
    rightActions(actionBtn));
  return { el, isDirty: () => false };
}

export function tokenForm(workspaceList, { onCreated = (_made) => {} } = {}) {
  const name = h("input", { id: "nt-name", type: "text", placeholder: "e.g. ci-deploy", maxlength: 32, autocomplete: "off" });
  const roleSelect = h("select", { id: "nt-role", "aria-label": "Role" },
    ROLES.map((r) => h("option", { value: r }, `${r}: ${ROLE_HELP[r]}`)));
  const warn = h("p", { class: "ds warn", role: "status", hidden: true },
    "admin lets this token manage Agent Tools (which run commands), System settings, Audit Log, and API Tokens across every Workspace.");

  const everywhereInput = h("input", { id: "nt-everywhere", type: "checkbox", checked: true });
  const everywhereLabel = h("label", { class: "check" }, everywhereInput, " Every Workspace (*)");
  const wsInputs = workspaceList.map((p) => {
    const input = h("input", { type: "checkbox", name: "nt-workspace", value: p.name, disabled: true });
    return { name: p.name, input, el: h("label", { class: "check" }, input, ` ${p.display_name || p.name}`, h("span", { class: "ds mono" }, ` ${p.name}`)) };
  });
  const wsBox = wsInputs.length ? h("div", { class: "token-ws-list" }, wsInputs.map((w) => w.el)) : null;
  const wsHint = h("span", { class: "ds" }, "Admin tokens always apply to every Workspace.");

  const syncScope = () => {
    const isAdmin = roleSelect.value === "admin";
    warn.hidden = !isAdmin;
    if (isAdmin) {
      everywhereInput.checked = true;
      everywhereInput.disabled = true;
    } else {
      everywhereInput.disabled = false;
    }
    const all = isAdmin || everywhereInput.checked;
    for (const w of wsInputs) {
      if (all) w.input.checked = false;
      w.input.disabled = all;
    }
    if (wsBox) wsBox.hidden = isAdmin;
    wsHint.textContent = isAdmin
      ? "Admin tokens always apply to every Workspace."
      : "Choose Every Workspace (*) or select one or more specific Workspaces.";
  };

  roleSelect.addEventListener("change", syncScope);
  everywhereInput.addEventListener("change", syncScope);
  syncScope();

  const expires = h("input", { id: "nt-expires", type: "datetime-local" });

  const guard = createFormGuard(() => JSON.stringify([
    name.value,
    roleSelect.value,
    everywhereInput.checked,
    wsInputs.map((w) => w.input.checked),
    expires.value,
  ]));

  const create = (event) => guard.run(async () => {
    const isAdmin = roleSelect.value === "admin";
    const workspaces = (isAdmin || everywhereInput.checked)
      ? ["*"]
      : wsInputs.filter((w) => w.input.checked).map((w) => w.name);
    const body = { name: name.value.trim(), role: roleSelect.value, workspaces };
    if (expires.value) body.expires_at = new Date(expires.value).toISOString();
    const made = await attemptForm(event.currentTarget, () => api("POST", "/tokens", body));
    if (!made) return;
    toast("Token created");
    showTokenSecretModal(made.token.name, made.secret, () => onCreated(made));
  });

  const reset = () => {
    name.value = "";
    roleSelect.value = ROLES[0];
    everywhereInput.checked = true;
    for (const w of wsInputs) w.input.checked = false;
    expires.value = "";
    syncScope();
    clearFieldErrors(el);
    guard.sync();
  };
  const cancel = () => {
    if (!guard.isDirty()) return;
    confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
  };
  const createButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn primary", type: "button", onclick: create }, "Create"));
  const cancelButton = /** @type {HTMLButtonElement} */ (h("button", { class: "btn", type: "button", onclick: cancel }, "Cancel"));

  const el = h("div", { class: "token-form", "data-testid": "token-form" },
    h("div", { class: "field", "data-field": "name" }, h("label", { for: "nt-name" }, "Name"), name, h("span", { class: "ds" }, "Letters and digits, 3 to 32.")),
    h("div", { class: "field", "data-field": "role" }, h("label", { for: "nt-role" }, "Role"), roleSelect, warn),
    h("div", { class: "field", "data-field": "workspaces" }, h("span", { class: "nm" }, "Workspaces"), everywhereLabel, wsBox, wsHint),
    h("div", { class: "field", "data-field": "expires_at" }, h("label", { for: "nt-expires" }, "Expires"), expires, h("span", { class: "ds" }, "Leave empty for no expiration.")),
    rightActions(createButton, cancelButton));
  bindFormActions(guard, el, { save: createButton, cancel: cancelButton });
  return { el, isDirty: guard.isDirty };
}

function tokenDetailsCell(t) {
  const line = (labelText, value, { soft = false, mono = false } = {}) => h(
    "div",
    { class: "summary-line" },
    h("span", { class: "summary-label" }, `${labelText}:`),
    h("span", {
      class: ["summary-value", soft ? "soft" : "", mono ? "mono" : ""].filter(Boolean).join(" "),
      title: value,
    }, value),
  );
  const workspaces = t.workspaces || [];
  let workspacesBlock;
  if (!workspaces.length) {
    workspacesBlock = line("Workspaces", "None", { soft: true });
  } else if (workspaces.includes("*")) {
    workspacesBlock = line("Workspaces", "Every Workspace");
  } else {
    workspacesBlock = h(
      "div",
      { class: "summary-group" },
      h("div", { class: "summary-line" }, h("span", { class: "summary-label" }, "Workspaces:")),
      h(
        "ul",
        { class: "summary-bullets" },
        ...workspaces.map((ws) => h(
          "li",
          { class: "summary-bullet" },
          h("span", { class: "summary-bullet-mark", "aria-hidden": "true" }, "-"),
          h("span", { class: "summary-value mono", title: ws }, ws),
        )),
      ),
    );
  }
  const expiresText = t.expires_at ? when(t.expires_at) : "Never";
  const state = tokenState(t);
  return h(
    "div",
    { class: "summary-lines" },
    line("Role", t.role),
    workspacesBlock,
    line("Expires", expiresText, { mono: Boolean(t.expires_at) }),
    h("div", { class: "summary-line summary-status" },
      h("span", { class: "summary-label" }, "Status:"),
      statusPill(state)),
  );
}

const tokensListState = {};

export async function tokensContent(host, itemId = null) {
  const listHash = systemSettingsRoute("tokens");
  if (itemId !== null) {
    const goList = () => { navigate(listHash); };
    if (itemId === "new") {
      host.setCrumb(["Personal access tokens", "New token"]);
      const workspaceList = await apiItems("/workspaces?archive=all").catch(() => []);
      if (!host.alive("tokens")) return;
      const form = tokenForm(workspaceList, {
        onCreated: () => goList(),
      });
      renderFormPage(host.body, listHash, form, "New token");
      return;
    }
    host.setCrumb(["Personal access tokens", itemId]);
    let found = null;
    try {
      const list = await apiItems("/tokens");
      found = list.find((t) => t.name === itemId) || null;
    } catch (error) {
      if (isAbort(error)) return;
      toast(error.message, true);
      goList();
      return;
    }
    if (!host.alive("tokens")) return;
    if (!found) {
      toast("Token not found", true);
      goList();
      return;
    }
    host.setCrumb(["Personal access tokens", found.name]);
    const showDetails = (token) => {
      const details = tokenDetails(token, {
        onRevoked: (updated) => {
          host.body.replaceChildren();
          showDetails(updated);
        },
        onDeleted: () => goList(),
      });
      renderFormPage(host.body, listHash, details, `Token ${token.name}`);
    };
    showDetails(found);
    return;
  }

  const open = (t) => { navigate(subRoute(listHash, t.name)); };
  const revoke = (t) => confirmDialog("Revoke this token?", async () => {
    if ((await attempt(() => api("POST", `/tokens/${encodeURIComponent(t.name)}/revoke`, {}))) !== undefined) {
      toast("Token revoked");
      await view.load();
    }
  }, { detail: "It stops working at once.", ok: "Revoke", tone: "danger" });
  const remove = (t) => confirmDialog("Delete this token?", async () => {
    if ((await attempt(() => api("DELETE", `/tokens/${encodeURIComponent(t.name)}`))) !== undefined) {
      toast("Token deleted");
      await view.load();
    }
  }, { detail: "This removes the token record permanently.", ok: "Delete", tone: "danger" });
  const view = createListView({
    label: "API Tokens", path: () => "/tokens", state: tokensListState, defaultSort: "name", defaultOrder: "asc",
    searchPlaceholder: "Search tokens", empty: "No tokens yet.", emptyFound: "No token matches.",
    filters: [{ key: "status", kind: "multi", label: "Status", param: "status", options: [["active", "Active"], ["revoked", "Revoked"], ["expired", "Expired"]] }],
    actions: [newButton(() => { navigate(subRoute(listHash, "new")); })],
    rowKey: (t) => t.name, onPick: null,
    columns: [
      { key: "name", title: "Name", width: "12rem", cell: (t) => h("b", { class: "summary-name-text", title: t.name }, t.name), sort: "name" },
      { key: "details", title: "Details", cell: tokenDetailsCell },
      {
        key: "actions",
        title: "Actions",
        width: "4.5rem",
        icon: true,
        stop: true,
        cell: (t) => h("div", { class: "table-row-actions" },
          iconButton("eye", `View ${t.name}`, () => open(t), { class: "small" }),
          tokenState(t) === "active"
            ? iconButton("ban", `Revoke ${t.name}`, () => revoke(t), { class: "small danger" })
            : iconButton("trash", `Delete ${t.name}`, () => remove(t), { class: "small danger" }),
        ),
      },
    ],
  });
  view.el.classList.add("summary-list");
  host.body.append(
    pageHead("Personal access tokens"),
    h("p", { class: "meta" }, TOKEN_INTRO),
    view.el,
  );
  await view.load();
  if (!host.alive("tokens")) return;
  host.watch({ workspace: null, areas: ["tokens"] }, () => { view.load().catch(() => {}); });
}
