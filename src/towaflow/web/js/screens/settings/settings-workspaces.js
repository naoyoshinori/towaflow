import { api, attempt, isAbort } from "../../core/api.js";
import { listAgentTools, listContainerProfiles } from "../../core/api-client.js";
import { when } from "../../core/format.js";
import { navigate, subRoute, systemSettingsRoute } from "../../core/router.js";
import { can, capabilities, loadWorkspaces } from "../../core/state.js";
import { rightActions } from "../../shell/right-panel.js";
import { closePopup, confirmDialog, h, icon, iconButton, newButton, openChipMenu, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { createListView } from "../../ui/list-view.js";
import { pageHead, renderFormPage } from "../../ui/page-layout.js";

const listState = {};

const DEFAULT_CONTAINER_PROFILE_NAME = "towaflow-antigravity";

const WORKSPACE_PLACEHOLDERS = {
  display_name: "e.g. My Project",
  name: "e.g. my-project",
  work_directory: "e.g. /path/to/my-project",
};
const WORKSPACE_NAME_HINT = "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.";
const WORKSPACE_DIR_HINT = "Absolute path to an existing host folder where Agents and Workflows run (optional in Docker mode).";
const EXECUTION_MODE_HINT = "Choose whether ACP Agents run directly on the host or inside a Docker Compose container.";
const EXECUTION_MODE_ADMIN_HINT = "Only administrators can change Execution mode or Container profile.";
const CONTAINER_DESTROY_DETAIL =
  "The container and any temporary state inside it (such as /tmp or packages installed at runtime) will be removed. " +
  "Files in your host Work directory are not deleted. The container will be recreated automatically on the next Chat or Job.";

/**
 * @param {string} message
 * @param {{ detail?: string | null, title?: string, ok?: string, tone?: "primary" | "danger" }} [options]
 * @returns {Promise<boolean>}
 */
function confirmAsync(message, options = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    const close = confirmDialog(message, () => { finish(true); }, options);
    const back = document.querySelector("body > .overlay:last-of-type");
    if (back) {
      const obs = new MutationObserver(() => {
        if (!back.isConnected) {
          obs.disconnect();
          finish(false);
        }
      });
      obs.observe(document.body, { childList: true });
    } else {
      close();
      finish(false);
    }
  });
}

function containerStatePill(state, testId = "ws-container-state") {
  const running = state === "running";
  return h(
    "span",
    { class: `status-pill ${running ? "s-running" : "s-stopped"}`, "data-testid": testId },
    running ? "Running" : "Stopped",
  );
}

// A Workspace made or edited here is also what the shell lists (its picker and the Settings tabs), so that list is read again.
const changed = async (request) => { const result = await request; await loadWorkspaces().catch(() => {}); return result; };

function menuSelectControl({
  id,
  testId = null,
  label,
  emptyLabel = "Select…",
  emptyMenuText = "No options available",
  list,
  initialValue = "",
  disabled = false,
  allowEmpty = false,
  onChange = () => {},
}) {
  let value = initialValue;
  const labelNode = h("span", { class: "form-select-label" });
  const button = /** @type {HTMLButtonElement} */ (h("button", {
    id,
    type: "button",
    class: "form-select-btn",
    ...(testId ? { "data-testid": testId } : {}),
    "aria-haspopup": "menu",
    "aria-expanded": "false",
    disabled,
    onclick: () => {
      if (button.getAttribute("aria-expanded") === "true") closePopup();
      else openChipMenu(button, menuItems(), { label });
    },
  }, labelNode, icon("chevron")));
  const paint = () => {
    button.dataset.value = value;
    if (!value) {
      labelNode.textContent = emptyLabel;
      labelNode.classList.add("is-empty");
      return;
    }
    const found = list.find(([v]) => v === value);
    labelNode.textContent = found ? found[1] : value;
    labelNode.classList.remove("is-empty");
  };
  const menuItems = () => {
    const items = list.length
      ? list.map(([v, text]) => ({
        text,
        current: v === value,
        onclick: () => {
          if (value === v) return;
          value = v;
          paint();
          onChange();
        },
      }))
      : [{ text: emptyMenuText, disabled: true }];
    if (allowEmpty && (list.length || value)) {
      items.push({
        text: emptyLabel,
        dividerBefore: true,
        current: !value,
        onclick: () => {
          if (!value) return;
          value = "";
          paint();
          onChange();
        },
      });
    }
    return items;
  };
  paint();
  return {
    el: button,
    getValue: () => value,
    setValue: (next) => {
      value = next || "";
      paint();
    },
  };
}

export async function workspacesContent(host, itemId = null) {
  const listHash = systemSettingsRoute("workspaces");
  if (itemId !== null) {
    const isNew = itemId === "new";
    const isAdmin = can("admin", null);
    if (isNew && !isAdmin) { navigate(listHash); return; }
    const crumb = (ws) => host.setCrumb(["Workspaces", ws ? (ws.display_name || ws.name) : "New Workspace"]);
    crumb(null);
    let current = null;
    if (!isNew) {
      try { current = await api("GET", `/workspaces/${encodeURIComponent(itemId)}`); } catch (error) {
        if (isAbort(error)) return;
        toast(error.message, true);
        navigate(listHash);
        return;
      }
      if (!host.alive("workspaces")) return;
      crumb(current);
    }

    let profiles = [];
    let acpTools = [];
    try {
      const [loadedProfiles, loadedTools] = await Promise.all([
        listContainerProfiles().catch(() => []),
        isAdmin ? listAgentTools().catch(() => []) : Promise.resolve([]),
      ]);
      profiles = loadedProfiles || [];
      acpTools = (loadedTools || []).filter((t) => t.type === "acp");
    } catch (error) {
      if (isAbort(error)) return;
    }
    if (!host.alive("workspaces")) return;

    const mayEdit = isNew ? isAdmin : can("user", current.name);
    const mayEditExecution = isAdmin;
    const dockerAvailable = capabilities?.features?.docker_compose_available !== false;

    const defaultMode = "docker";
    const defaultProfile = profiles.some((p) => p.name === DEFAULT_CONTAINER_PROFILE_NAME)
      ? DEFAULT_CONTAINER_PROFILE_NAME
      : "";
    const initialMode = current ? (current.execution_mode || "host") : defaultMode;
    const initialProfile = current ? (current.container_profile_name || "") : defaultProfile;

    const title = h("input", {
      id: "ws-display-name",
      type: "text",
      placeholder: WORKSPACE_PLACEHOLDERS.display_name,
      value: current ? (current.display_name || "") : "",
      disabled: !mayEdit,
    });
    const id = h("input", {
      id: "ws-name",
      type: "text",
      placeholder: WORKSPACE_PLACEHOLDERS.name,
      value: current ? current.name : "",
      disabled: Boolean(current) || !mayEdit,
    });
    const folder = h("input", {
      id: "ws-work-directory",
      type: "text",
      class: "mono",
      placeholder: WORKSPACE_PLACEHOLDERS.work_directory,
      value: current ? (current.work_directory || "") : "",
      disabled: !mayEdit,
    });

    const profileList = profiles.map((p) => [p.name, p.display_name || p.name]);
    if (initialProfile && !profileList.some(([v]) => v === initialProfile)) {
      profileList.push([initialProfile, `${initialProfile} (missing)`]);
    }

    let syncProbeButton = () => {};
    let syncProfileVisibility = () => {};

    const executionMode = menuSelectControl({
      id: "ws-execution-mode",
      testId: "ws-execution-mode",
      label: "Execution mode",
      list: [["host", "Host"], ["docker", "Docker"]],
      initialValue: initialMode,
      disabled: !mayEditExecution,
      allowEmpty: false,
      onChange: () => {
        if (executionMode.getValue() === "docker" && !containerProfile.getValue() && defaultProfile) {
          containerProfile.setValue(defaultProfile);
        }
        syncProfileVisibility();
        syncProbeButton();
        guard.sync();
      },
    });
    const containerProfile = menuSelectControl({
      id: "ws-container-profile",
      testId: "ws-container-profile",
      label: "Container profile",
      emptyLabel: "No Container Profile",
      emptyMenuText: "No Container Profiles yet",
      list: profileList,
      initialValue: initialProfile,
      disabled: !mayEditExecution,
      allowEmpty: false,
      onChange: () => {
        syncProbeButton();
        guard.sync();
      },
    });
    const profileField = h(
      "div",
      { class: "field", "data-field": "container_profile_name", "data-testid": "ws-container-profile-field" },
      h("label", { for: "ws-container-profile" }, "Container profile"),
      containerProfile.el,
      !dockerAvailable
        ? h("span", { class: "ds" }, "Docker Compose was not detected on this host.")
        : h("span", { class: "ds" }, "Docker Compose environment used when running ACP Agents in this Workspace."),
    );
    const editContainerBadgeSlot = h("span", null);
    const editContainerStatusField = h(
      "div",
      { class: "summary-line summary-status", "data-testid": "ws-edit-container-status-field" },
      h("span", { class: "summary-label" }, "Container:"),
      editContainerBadgeSlot,
    );
    const paintEditContainerState = () => {
      const showStatus = Boolean(current) && current.execution_mode === "docker" && executionMode.getValue() === "docker";
      editContainerStatusField.hidden = !showStatus;
      if (showStatus) {
        editContainerBadgeSlot.replaceChildren(
          containerStatePill(current.container_state || "stopped", "ws-edit-container-state"),
        );
      }
    };
    syncProfileVisibility = () => {
      profileField.hidden = executionMode.getValue() !== "docker";
      paintEditContainerState();
    };
    syncProfileVisibility();

    const guard = createFormGuard(() => JSON.stringify([
      id.value,
      title.value,
      folder.value,
      executionMode.getValue(),
      containerProfile.getValue(),
    ]));
    const isDirty = () => mayEdit && guard.isDirty();

    // Connection test section (admin only — available on both New and Edit forms, testing current unsaved values).
    let probeSection = null;
    if (isAdmin) {
      let probing = false;
      const agentList = acpTools.map((t) => [t.name, t.display_name || t.name]);
      const agentSelect = menuSelectControl({
        id: "ws-probe-agent",
        testId: "ws-probe-agent-select",
        label: "Agent Tool",
        emptyLabel: "No Agent Tool",
        emptyMenuText: "No ACP Agent Tools registered",
        list: agentList,
        initialValue: "",
        disabled: !agentList.length,
        allowEmpty: true,
        onChange: () => { syncProbeButton(); },
      });
      const probeStatus = h("span", { class: "st", "data-testid": "ws-probe-status" });
      const probeTime = h("span", { class: "meta" });
      const probeSummary = h("div", { class: "probe-summary-row", "data-testid": "ws-probe-tested", hidden: true }, probeStatus, probeTime);
      const probeResult = h("pre", { class: "cmdpreview", "data-testid": "ws-probe-result", "aria-live": "polite" });
      const probeDetails = h(
        "details",
        { class: "fold probe-fold", "data-testid": "ws-probe-details", hidden: true },
        h("summary", null, h("span", null, "Response JSON"), h("span", { class: "fold-arrow", "aria-hidden": "true" }, icon("chevron"))),
        probeResult,
      );
      const probeButton = /** @type {HTMLButtonElement} */ (h(
        "button",
        { class: "btn", type: "button", "data-testid": "ws-probe-button" },
        "Test connection",
      ));
      syncProbeButton = () => {
        const missingDockerProfile = executionMode.getValue() === "docker" && !containerProfile.getValue();
        probeButton.disabled = probing || !agentSelect.getValue() || missingDockerProfile;
      };
      syncProbeButton();
      probeButton.addEventListener("click", async () => {
        const chosen = agentSelect.getValue();
        if (!chosen) return;
        probing = true;
        syncProbeButton();
        probeSummary.hidden = false;
        probeStatus.className = "st";
        probeStatus.replaceChildren("Connecting…");
        probeTime.textContent = "";
        probeDetails.hidden = true;
        try {
          const probePath = current
            ? `/workspaces/${encodeURIComponent(current.name)}/probe-agent`
            : "/workspaces/probe-agent";
          const r = await api("POST", probePath, {
            agent_tool_name: chosen,
            work_directory: folder.value.trim() || null,
            execution_mode: executionMode.getValue(),
            container_profile_name: executionMode.getValue() === "docker" ? (containerProfile.getValue() || null) : null,
          });
          const ok = Boolean(r.ok);
          probeStatus.className = "st " + (ok ? "ok" : "bad");
          probeStatus.replaceChildren(h("i"), ok ? "Connected" : "Failed");
          probeTime.textContent = `Last tested: ${when(new Date().toISOString())}`;
          probeResult.classList.toggle("bad", !ok);
          probeResult.textContent = ok ? JSON.stringify(r.result, null, 2) : (r.message || "Connection test failed");
          probeDetails.hidden = false;
        } catch (error) {
          probeStatus.className = "st bad";
          probeStatus.replaceChildren(h("i"), "Failed");
          probeTime.textContent = `Last tested: ${when(new Date().toISOString())}`;
          probeResult.classList.add("bad");
          probeResult.textContent = error.message;
          probeDetails.hidden = false;
        } finally {
          probing = false;
          syncProbeButton();
        }
      });
      probeSection = h(
        "div",
        { class: "form-section-sep", "data-testid": "ws-probe-section" },
        h("div", { class: "field" }, h("label", { for: "ws-probe-agent" }, "Agent Tool"), agentSelect.el),
        h(
          "div",
          { class: "field" },
          h("span", { class: "nm" }, "Connection"),
          h("div", { class: "form-actions probe-action-row" }, probeButton, probeSummary),
          h("span", { class: "ds" }, "Tests the selected Agent Tool using the Work directory, Execution mode, and Container profile shown above."),
          probeDetails,
        ),
      );
    }

    const reset = () => {
      title.value = current ? (current.display_name || "") : "";
      id.value = current ? current.name : "";
      folder.value = current ? (current.work_directory || "") : "";
      executionMode.setValue(current ? (current.execution_mode || "host") : defaultMode);
      containerProfile.setValue(current ? (current.container_profile_name || "") : defaultProfile);
      syncProfileVisibility();
      syncProbeButton();
      clearFieldErrors(el);
      guard.sync();
    };
    const cancel = () => {
      if (!isDirty()) return;
      confirmDialog("Discard unsaved changes?", reset, { ok: "Discard", tone: "danger" });
    };
    const save = (event) => {
      const anchor = event.currentTarget;
      return guard.run(async () => {
        const creating = !current;
        const modeValue = executionMode.getValue();
        const profileValue = containerProfile.getValue();
        const nextFolder = folder.value.trim() || null;
        const nextProfile = modeValue === "docker" ? (profileValue || null) : null;

        if (!creating) {
          const workDirChanged = nextFolder !== (current.work_directory || null);
          const modeChanged = mayEditExecution && modeValue !== (current.execution_mode || "host");
          const profileChanged = mayEditExecution && nextProfile !== (current.container_profile_name || null);
          if (workDirChanged || modeChanged || profileChanged) {
            let isRunning = current.container_state === "running";
            if (!isRunning && current.execution_mode === "docker") {
              try {
                const latest = await api("GET", `/workspaces/${encodeURIComponent(current.name)}`);
                if (latest && latest.container_state) {
                  current = { ...current, container_state: latest.container_state, container_active: latest.container_active };
                  isRunning = latest.container_state === "running";
                  paintEditContainerState();
                }
              } catch (_) {
                // Ignore refresh failures and fall back to the loaded state; the PATCH itself enforces the 409 guard.
              }
            }
            if (isRunning) {
              const ok = await confirmAsync(
                `Save changes and remove container for "${current.display_name || current.name}"?`,
                { detail: CONTAINER_DESTROY_DETAIL, ok: "Save", tone: "danger" },
              );
              if (!ok) return;
            }
          }
        }

        const body = creating
          ? {
            name: id.value.trim(),
            display_name: title.value.trim() || id.value.trim(),
            work_directory: nextFolder,
            execution_mode: modeValue,
            container_profile_name: nextProfile,
          }
          : {
            display_name: title.value.trim(),
            work_directory: nextFolder,
            ...(mayEditExecution ? {
              execution_mode: modeValue,
              container_profile_name: nextProfile,
            } : {}),
          };
        const saved = await attemptForm(anchor, () => changed(
          creating
            ? api("POST", "/workspaces", body)
            : api("PATCH", `/workspaces/${encodeURIComponent(current.name)}`, body),
        ));
        const errTarget = el.querySelector(".fe")?.previousElementSibling;
        if (errTarget instanceof HTMLElement) errTarget.focus();
        if (saved === undefined) return;
        toast("Workspace saved");
        current = saved;
        id.value = saved.name;
        id.disabled = true;
        title.value = saved.display_name || "";
        folder.value = saved.work_directory || "";
        executionMode.setValue(saved.execution_mode || "host");
        containerProfile.setValue(saved.container_profile_name || "");
        syncProfileVisibility();
        syncProbeButton();
        guard.markSaved();
        crumb(saved);
        if (creating) history.replaceState(null, "", subRoute(listHash, saved.name));
      });
    };

    const saveButton = mayEdit ? /** @type {HTMLButtonElement} */ (h("button", { class: "btn primary", "data-testid": "ws-save", type: "button", onclick: save }, "Save")) : null;
    const cancelButton = mayEdit ? /** @type {HTMLButtonElement} */ (h("button", { class: "btn", "data-testid": "ws-cancel", type: "button", onclick: cancel }, "Cancel")) : null;
    const el = h(
      "div",
      { class: "workspace-form", "data-testid": "workspace-form" },
      h("div", { class: "field", "data-field": "display_name" }, h("label", { for: "ws-display-name" }, "Display name"), title),
      h("div", { class: "field", "data-field": "name" }, h("label", { for: "ws-name" }, "Name"), id, h("span", { class: "ds" }, WORKSPACE_NAME_HINT)),
      h("div", { class: "field", "data-field": "work_directory" }, h("label", { for: "ws-work-directory" }, "Work directory"), folder, h("span", { class: "ds" }, WORKSPACE_DIR_HINT)),
      h(
        "div",
        { class: "form-section-sep", "data-testid": "ws-execution-section" },
        h(
          "div",
          { class: "field", "data-field": "execution_mode" },
          h("label", { for: "ws-execution-mode" }, "Execution mode"),
          executionMode.el,
          h("span", { class: "ds" }, mayEditExecution ? EXECUTION_MODE_HINT : EXECUTION_MODE_ADMIN_HINT),
        ),
        profileField,
        editContainerStatusField,
      ),
      probeSection,
      mayEdit
        ? rightActions(saveButton, cancelButton)
        : h("p", { class: "meta" }, "This credential does not allow changing this."),
    );
    if (mayEdit) bindFormActions(guard, el, { save: saveButton, cancel: cancelButton });
    renderFormPage(host.body, listHash, { el, isDirty }, current ? "Edit Workspace" : "New Workspace");
    return;
  }

  let profileNames = new Map();
  const refreshProfiles = async () => {
    const loaded = await listContainerProfiles().catch(() => []);
    profileNames = new Map((loaded || []).map((p) => [p.name, p.display_name || p.name]));
  };
  await refreshProfiles();
  if (!host.alive("workspaces")) return;

  const open = (p) => { navigate(subRoute(listHash, p.name)); };
  const destroyContainer = (p) => confirmDialog(
    `Destroy container for "${p.display_name || p.name}"?`,
    async () => {
      if ((await attempt(() => api("DELETE", `/workspaces/${encodeURIComponent(p.name)}/container`))) !== undefined) {
        toast("Container destroyed");
        await view.load();
      }
    },
    { detail: CONTAINER_DESTROY_DETAIL, ok: "Destroy", tone: "danger" },
  );
  const archiveWorkspace = (p) => confirmDialog(
    "Archive this Workspace?",
    async () => {
      if ((await attempt(() => changed(api("PATCH", `/workspaces/${encodeURIComponent(p.name)}`, { archived: true })))) !== undefined) {
        toast("Workspace archived");
        await view.load();
      }
    },
    {
      detail: p.execution_mode === "docker" && p.container_state === "running"
        ? `You can unarchive it later from Settings → Archive. ${CONTAINER_DESTROY_DETAIL}`
        : "You can unarchive it later from Settings → Archive.",
      ok: "Archive",
      tone: "primary",
    },
  );
  const view = createListView({
    label: "Workspaces", path: () => "/workspaces", state: listState, defaultSort: "display_name", defaultOrder: "asc",
    fixed: () => ({ archive: "active" }),
    searchPlaceholder: "Search workspaces", empty: "No Workspaces yet.", emptyFound: "No Workspace matches.",
    actions: can("admin", null) ? [newButton(() => { navigate(subRoute(listHash, "new")); })] : [],
    rowKey: (p) => p.name, onPick: null,
    columns: [
      {
        key: "display_name",
        title: "Display name",
        width: "12rem",
        sort: "display_name",
        cell: (p) => {
          const text = p.display_name || p.name;
          return h("div", { class: "summary-name-cell" }, h("b", { class: "summary-name-text", title: text }, text));
        },
      },
      { key: "name", title: "Name", width: "11rem", sort: "name", cls: "mono soft", cell: (p) => p.name },
      {
        key: "settings",
        title: "Settings",
        cell: (p) => {
          const line = (labelText, value, { mono = false, soft = false } = {}) => h(
            "div",
            { class: "summary-line" },
            h("span", { class: "summary-label" }, `${labelText}:`),
            h("span", { class: ["summary-value", mono ? "mono" : "", soft ? "soft" : ""].filter(Boolean).join(" "), title: value }, value),
          );
          const isDocker = p.execution_mode === "docker";
          const profileLabel = p.container_profile_name
            ? (profileNames.get(p.container_profile_name) || p.container_profile_name)
            : null;
          const workDir = p.work_directory || "—";
          return h(
            "div",
            { class: "summary-lines" },
            line("Work directory", workDir, { mono: Boolean(p.work_directory), soft: !p.work_directory }),
            line("Execution mode", isDocker ? "Docker" : "Host"),
            ...(isDocker ? [
              line("Container profile", profileLabel || "—", { soft: !profileLabel }),
              h(
                "div",
                { class: "summary-line summary-status" },
                h("span", { class: "summary-label" }, "Container:"),
                containerStatePill(p.container_state || "stopped"),
              ),
            ] : []),
          );
        },
      },
      {
        key: "actions",
        title: "Actions",
        width: "6.5rem",
        icon: true,
        stop: true,
        cell: (p) => {
          const isDocker = p.execution_mode === "docker";
          let destroyControl = null;
          if (isDocker && can("admin", null)) {
            const isRunning = p.container_state === "running";
            const isActive = Boolean(p.container_active);
            const disabled = !isRunning || isActive;
            const label = isActive
              ? "Cannot destroy container while an Agent is running in this Workspace."
              : (isRunning ? `Destroy container for ${p.display_name || p.name}` : "Container is not running");
            const btn = iconButton("stop", label, () => destroyContainer(p), {
              class: isRunning && !isActive ? "small danger" : "small",
              disabled,
            });
            btn.dataset.testid = "ws-destroy-container";
            destroyControl = h("span", { class: "iconbtn-wrap", title: label }, btn);
          }
          return h("div", { class: "table-row-actions" },
            destroyControl,
            iconButton(can("user", p.name) ? "edit" : "eye", `${can("user", p.name) ? "Edit" : "View"} ${p.display_name || p.name}`, () => open(p), { class: "small" }),
            can("user", p.name) ? iconButton("archive", `Archive ${p.display_name || p.name}`, () => archiveWorkspace(p), { class: "small" }) : null,
          );
        },
      },
    ],
  });
  view.el.classList.add("summary-list");
  host.body.append(
    pageHead("Workspaces"),
    h("p", { class: "meta" }, "A Workspace is a unit of work in TowaFlow."),
    view.el,
  );
  await view.load();
  if (!host.alive("workspaces")) return;
  host.watch({ workspace: "*", areas: ["workspaces"] }, async () => {
    await refreshProfiles();
    await view.load().catch(() => {});
  });
}
