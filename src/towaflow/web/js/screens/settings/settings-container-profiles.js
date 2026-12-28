import { api, attempt, isAbort } from "../../core/api.js";
import { when } from "../../core/format.js";
import { navigate, subRoute, systemSettingsRoute } from "../../core/router.js";
import { can, capabilities } from "../../core/state.js";
import { rightActions } from "../../shell/right-panel.js";
import { confirmDialog, h, icon, iconButton, newButton, toast } from "../../ui/dom.js";
import { attemptForm, clearFieldErrors } from "../../ui/field-errors.js";
import { bindFormActions, createFormGuard } from "../../ui/form.js";
import { createListView } from "../../ui/list-view.js";
import { pageHead, renderFormPage } from "../../ui/page-layout.js";

const listState = {};

const DEFAULT_COMPOSE_TEMPLATE = `services:
  agent:
    # Build from ghcr.io/naoyoshinori/towaflow-base:0.1 for other ACP CLIs
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    working_dir: /workspace
    # On Windows Docker Desktop, uncomment user: "0:0" and mount credentials under /root/
    # (NTFS bind mounts appear as root:root, blocking non-root reads of 0600 OAuth tokens):
    # user: "0:0"
    volumes:
      - "\${TOWAFLOW_WORK_DIR}:/workspace"
      # Mount provider credentials or persistent state (Linux / macOS):
      # - ~/.gemini:/home/towaflow/.gemini
      # - ~/.config/antigravity:/home/towaflow/.config/antigravity
      # Mount provider credentials on Windows (with user: "0:0"):
      # - ~/.gemini:/root/.gemini
      # - ~/.config/antigravity:/root/.config/antigravity
    # Forward host API keys (also add to security.pass_env in config.toml):
    # environment:
    #   - ANTHROPIC_API_KEY
    #   - GEMINI_API_KEY
    #   - OPENAI_API_KEY
`;

const COMPOSE_VARIABLES = [
  ["TOWAFLOW_WORK_DIR", "Resolved host work_directory of the Workspace (or Queue override). Volume mounts referencing it are skipped when unset."],
  ["TOWAFLOW_WORK_DIR_NAME", "Directory name of the resolved host work_directory. Volume mounts referencing it are skipped when unset."],
];

const PROFILE_NAME_HINT = "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.";
const PROFILE_SERVICE_HINT = "Compose service name where towaflow-runner executes (e.g. agent).";
const PROFILE_CONTAINER_DESTROY_DETAIL =
  "Any running Workspace containers using this Container Profile and temporary state inside them " +
  "(such as /tmp or packages installed at runtime) will be removed. Files in your host Work directory are not deleted. " +
  "Containers will be recreated automatically on the next Chat or Job.";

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
const profileYamlHint = () => h(
  "span",
  null,
  "Variables: ",
  ...COMPOSE_VARIABLES.flatMap(([varName, description], index) => [
    ...(index > 0 ? [" "] : []),
    h("code", { title: description }, `\${${varName}}`),
  ]),
);

export async function containerProfilesContent(host, itemId = null) {
  const listHash = systemSettingsRoute("container-profiles");
  const isAdmin = can("admin", null);
  const dockerAvailable = capabilities?.features?.docker_compose_available !== false;

  if (itemId !== null) {
    const isNew = itemId === "new";
    if (isNew && !isAdmin) {
      navigate(listHash);
      return;
    }
    const crumb = (p) => host.setCrumb(["Container Profiles", p ? (p.display_name || p.name) : "New Container Profile"]);
    crumb(null);

    let current = null;
    if (!isNew) {
      try {
        current = await api("GET", `/container-profiles/${encodeURIComponent(itemId)}`);
      } catch (error) {
        if (isAbort(error)) return;
        toast(error.message, true);
        navigate(listHash);
        return;
      }
      if (!host.alive("container-profiles")) return;
      crumb(current);
    }

    const mayEdit = isAdmin;
    const displayName = h("input", {
      id: "cp-display-name",
      "data-testid": "container-profile-display-name",
      type: "text",
      placeholder: "e.g. Antigravity (Custom)",
      value: current ? (current.display_name || "") : "",
      disabled: !mayEdit,
    });
    const name = h("input", {
      id: "cp-name",
      "data-testid": "container-profile-name",
      type: "text",
      placeholder: "e.g. antigravity-custom",
      value: current ? current.name : "",
      disabled: Boolean(current) || !mayEdit,
    });
    const service = h("input", {
      id: "cp-service",
      "data-testid": "container-profile-service",
      type: "text",
      class: "mono",
      placeholder: "e.g. agent",
      value: current ? (current.service || "agent") : "agent",
      disabled: !mayEdit,
    });
    const composeYaml = h("textarea", {
      id: "cp-compose-yaml",
      "data-testid": "container-profile-yaml",
      class: "mono",
      rows: 16,
      spellcheck: "false",
      placeholder: DEFAULT_COMPOSE_TEMPLATE,
      disabled: !mayEdit,
    }, current ? (current.compose_yaml || "") : DEFAULT_COMPOSE_TEMPLATE);

    let probeState = current?.probe_result ? structuredClone(current.probe_result) : null;
    const probeStatus = h("span", { class: "st", "data-testid": "container-profile-probe-status" });
    const probeTime = h("span", { class: "meta" });
    const probeSummaryLine = h("div", { class: "probe-summary-row", "data-testid": "container-profile-probe-tested", hidden: true }, probeStatus, probeTime);
    const probeWarnings = h("div", { "data-testid": "container-profile-probe-warnings", hidden: true });
    const probeResult = h("pre", { class: "cmdpreview", "data-testid": "container-profile-probe-result", "aria-live": "polite" });
    const probeDetails = h(
      "details",
      { class: "fold probe-fold", "data-testid": "container-profile-probe-details", hidden: true },
      h("summary", null, h("span", null, "Response JSON"), h("span", { class: "fold-arrow", "aria-hidden": "true" }, icon("chevron"))),
      probeResult,
    );
    const probeButton = mayEdit
      ? /** @type {HTMLButtonElement} */ (h("button", { class: "btn", "data-testid": "container-profile-probe-button", type: "button" }, "Test connection"))
      : null;

    const paintProbe = () => {
      probeSummaryLine.hidden = probeDetails.hidden = !probeState;
      probeWarnings.hidden = true;
      probeWarnings.replaceChildren();
      if (!probeState) return;
      probeStatus.className = "st " + (probeState.ok ? "ok" : "bad");
      const versionInfo = probeState.ok && probeState.result?.runner_version
        ? `Connected (runner ${probeState.result.runner_version}, protocol ${probeState.result.protocol_version})`
        : (probeState.ok ? "Connected" : "Failed");
      probeStatus.replaceChildren(h("i"), versionInfo);
      probeTime.textContent = probeState.tested_at ? `Last tested: ${when(probeState.tested_at)}` : "";
      const warns = Array.isArray(probeState.warnings) ? probeState.warnings : [];
      if (warns.length) {
        probeWarnings.hidden = false;
        probeWarnings.replaceChildren(...warns.map((w) => h("p", { class: "note", role: "status" }, `Warning: ${w}`)));
      }
      probeResult.classList.toggle("bad", !probeState.ok);
      probeResult.textContent = probeState.ok ? JSON.stringify(probeState.result, null, 2) : (probeState.message || "Probe failed");
    };

    const syncProbeButton = () => {
      if (!probeButton) return;
      probeButton.disabled = !service.value.trim() || !composeYaml.value.trim();
    };

    const guard = createFormGuard(() => JSON.stringify([
      name.value,
      displayName.value,
      service.value,
      composeYaml.value,
      probeState,
    ]));
    const isDirty = () => mayEdit && guard.isDirty();

    if (probeButton) {
      probeButton.addEventListener("click", async () => {
        probeButton.disabled = true;
        probeSummaryLine.hidden = false;
        probeStatus.className = "st";
        probeStatus.replaceChildren("Connecting…");
        probeTime.textContent = "";
        probeWarnings.hidden = true;
        probeDetails.hidden = true;
        try {
          const r = await api("POST", "/container-profiles/probe", {
            service: service.value.trim(),
            compose_yaml: composeYaml.value,
          });
          probeState = {
            ok: Boolean(r.ok),
            result: r.ok ? r.result : null,
            message: r.ok ? null : r.message,
            warnings: Array.isArray(r.warnings) ? r.warnings : [],
            tested_at: new Date().toISOString(),
          };
        } catch (error) {
          probeState = {
            ok: false,
            result: null,
            message: error.message,
            warnings: [],
            tested_at: new Date().toISOString(),
          };
        } finally {
          syncProbeButton();
        }
        paintProbe();
        guard.sync();
      });
      service.addEventListener("input", syncProbeButton);
      composeYaml.addEventListener("input", syncProbeButton);
      syncProbeButton();
    }
    paintProbe();

    const reset = () => {
      displayName.value = current ? (current.display_name || "") : "";
      name.value = current ? current.name : "";
      service.value = current ? (current.service || "agent") : "agent";
      composeYaml.value = current ? (current.compose_yaml || "") : DEFAULT_COMPOSE_TEMPLATE;
      probeState = current?.probe_result ? structuredClone(current.probe_result) : null;
      clearFieldErrors(el);
      syncProbeButton();
      paintProbe();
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
        const nextService = service.value.trim();
        const nextYaml = composeYaml.value;
        if (!creating && (nextService !== (current.service || "") || nextYaml !== (current.compose_yaml || ""))) {
          const ok = await confirmAsync(
            `Update "${current.display_name || current.name}" and remove affected containers?`,
            { detail: PROFILE_CONTAINER_DESTROY_DETAIL, ok: "Save", tone: "danger" },
          );
          if (!ok) return;
        }
        const saved = await attemptForm(anchor, () => (
          creating
            ? api("POST", "/container-profiles", {
              name: name.value.trim(),
              display_name: displayName.value.trim() || name.value.trim(),
              service: nextService,
              compose_yaml: nextYaml,
              probe_result: probeState,
            })
            : api("PATCH", `/container-profiles/${encodeURIComponent(current.name)}`, {
              display_name: displayName.value.trim(),
              service: nextService,
              compose_yaml: nextYaml,
              probe_result: probeState,
            })
        ));
        const errTarget = el.querySelector(".fe")?.previousElementSibling;
        if (errTarget instanceof HTMLElement) errTarget.focus();
        if (saved === undefined) return;
        toast("Container Profile saved");
        current = saved;
        name.value = saved.name;
        name.disabled = true;
        displayName.value = saved.display_name || "";
        service.value = saved.service || "";
        composeYaml.value = saved.compose_yaml || "";
        probeState = saved.probe_result ? structuredClone(saved.probe_result) : null;
        paintProbe();
        guard.markSaved();
        crumb(saved);
        if (creating) history.replaceState(null, "", subRoute(listHash, saved.name));
      });
    };

    const saveButton = mayEdit ? /** @type {HTMLButtonElement} */ (h("button", { class: "btn primary", "data-testid": "container-profile-save", type: "button", onclick: save }, "Save")) : null;
    const cancelButton = mayEdit ? /** @type {HTMLButtonElement} */ (h("button", { class: "btn", "data-testid": "container-profile-cancel", type: "button", onclick: cancel }, "Cancel")) : null;

    const el = h(
      "div",
      { class: "container-profile-form", "data-testid": "container-profile-form" },
      !dockerAvailable
        ? h("p", { class: "note", role: "status" }, "Docker Compose was not detected on this host. Container profiles can still be edited, but Docker execution requires Docker Compose.")
        : null,
      h("div", { class: "field", "data-field": "display_name" }, h("label", { for: "cp-display-name" }, "Display name"), displayName),
      h("div", { class: "field", "data-field": "name" }, h("label", { for: "cp-name" }, "Name"), name, h("span", { class: "ds" }, PROFILE_NAME_HINT)),
      h("div", { class: "field", "data-field": "service" }, h("label", { for: "cp-service" }, "Service"), service, h("span", { class: "ds" }, PROFILE_SERVICE_HINT)),
      mayEdit
        ? h("div", { class: "field", "data-field": "compose_yaml" }, h("label", { for: "cp-compose-yaml" }, "Compose YAML"), composeYaml, h("span", { class: "ds" }, profileYamlHint()))
        : h("p", { class: "meta" }, "Compose YAML is visible to administrators only."),
      mayEdit
        ? h(
          "div",
          { class: "field", "data-field": "probe_result", "data-testid": "container-profile-connection-section" },
          h("span", { class: "nm" }, "Connection"),
          h("div", { class: "form-actions probe-action-row" }, probeButton, probeSummaryLine),
          probeWarnings,
          probeDetails,
        )
        : null,
      mayEdit
        ? rightActions(saveButton, cancelButton)
        : h("p", { class: "meta" }, "This credential does not allow changing Container Profiles."),
    );
    if (mayEdit) bindFormActions(guard, el, { save: saveButton, cancel: cancelButton });
    renderFormPage(host.body, listHash, { el, isDirty }, current ? "Edit Container Profile" : "New Container Profile");
    return;
  }

  const open = (p) => { navigate(subRoute(listHash, p.name)); };
  const removeProfile = (p) => confirmDialog(
    "Delete this Container Profile?",
    async () => {
      if ((await attempt(() => api("DELETE", `/container-profiles/${encodeURIComponent(p.name)}`))) !== undefined) {
        toast("Container Profile deleted");
        await view.load();
      }
    },
    {
      detail: `Any Docker-mode Workspace referencing this profile will need another Container Profile before running ACP Agents. ${PROFILE_CONTAINER_DESTROY_DETAIL}`,
      ok: "Delete",
      tone: "danger",
    },
  );

  const view = createListView({
    label: "Container Profiles",
    path: () => "/container-profiles",
    state: listState,
    defaultSort: "display_name",
    defaultOrder: "asc",
    searchPlaceholder: "Search container profiles",
    empty: "No Container Profiles yet.",
    emptyFound: "No Container Profile matches.",
    actions: isAdmin ? [newButton(() => { navigate(subRoute(listHash, "new")); })] : [],
    rowKey: (p) => p.name,
    onPick: null,
    columns: [
      { key: "display_name", title: "Display name", sort: "display_name", cell: (p) => h("b", null, p.display_name || p.name) },
      { key: "name", title: "Name", width: "14rem", sort: "name", cls: "mono soft", cell: (p) => p.name },
      {
        key: "actions",
        title: "Actions",
        width: "4.5rem",
        icon: true,
        stop: true,
        cell: (p) => h("div", { class: "table-row-actions" },
          iconButton(isAdmin ? "edit" : "eye", `${isAdmin ? "Edit" : "View"} ${p.display_name || p.name}`, () => open(p), { class: "small" }),
          isAdmin ? iconButton("trash", `Delete ${p.display_name || p.name}`, () => removeProfile(p), { class: "small danger" }) : null,
        ),
      },
    ],
  });

  host.body.append(
    pageHead("Container Profiles"),
    h("p", { class: "meta" }, "Configure Docker container environments for running Agents."),
    ...(!dockerAvailable
      ? [h("p", { class: "note", role: "status" }, "Docker Compose was not detected on this host.")]
      : []),
    view.el,
  );
  await view.load();
  if (!host.alive("container-profiles")) return;
  host.watch({ workspace: "*", areas: ["definitions"] }, () => { view.load().catch(() => {}); });
}
