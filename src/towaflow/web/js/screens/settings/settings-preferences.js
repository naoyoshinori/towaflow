import { api } from "../../core/api.js";
import { can, loadPreferences, setPreferences } from "../../core/state.js";
import { h, toast } from "../../ui/dom.js";
import { attemptForm } from "../../ui/field-errors.js";
import { fieldRow, formActions, selectField } from "../../ui/form.js";

const RUNTIME_DEFAULTS = { max_concurrent_runs: 4, background_wait_timeout_sec: 3600 };

// General: language and background automation preferences. Any authenticated credential reads them; changing them needs `user` or `admin`.
export async function preferencesContent(host) {
  const res = await api("GET", "/client-preferences/towaflow.web");
  if (!host.alive("general")) return;
  const values = res?.values || {};
  const current = {
    language: typeof values.language === "string" ? values.language : "en",
    background_automation: values.background_automation === true,
  };
  setPreferences(current);
  const mayChange = can("user", null);
  const language = selectField({
    id: "sp-language",
    disabled: !mayChange,
    value: current.language,
    options: [["en", "English"], ["ja", "日本語"]],
  });
  const automation = h("input", {
    type: "checkbox",
    role: "switch",
    id: "sp-automation",
    "aria-labelledby": "sp-automation-label",
    checked: current.background_automation === true,
    disabled: !mayChange,
  });
  const automationSection = h(
    "div",
    { class: "toggle-row settings-toggle-row", "data-field": "background_automation" },
    h(
      "div",
      { class: "toggle-row-copy" },
      h("span", { class: "toggle-row-title", id: "sp-automation-label" }, "Background automation"),
      h("p", { class: "toggle-row-lead" }, "Show Queues, Jobs, Workflows and Run History"),
      h("p", { class: "toggle-row-desc" }, "Off: Tasks run directly in a new Chat. On: Tasks can also be added to Queues and run as background Jobs."),
    ),
    h(
      "label",
      { class: "toggle-switch" },
      automation,
      h("span", { class: "toggle-track", "aria-hidden": "true" }),
    ),
  );
  const isDirty = () => language.value !== current.language || automation.checked !== current.background_automation;
  const saveBtn = mayChange ? h("button", { class: "btn primary", type: "button", disabled: true, onclick: async (event) => {
    if (!isDirty()) return;
    const done = await attemptForm(event.currentTarget, () => api("PATCH", "/client-preferences/towaflow.web", {
      values: { language: language.value, background_automation: automation.checked },
    }));
    if (done === undefined) return;
    toast("Preferences saved");
    await loadPreferences();
    window.dispatchEvent(new HashChangeEvent("hashchange"));  // redraw screens when Background automation changes
  } }, "Save") : null;
  if (saveBtn) {
    const syncSave = () => { saveBtn.disabled = !isDirty(); };
    language.addEventListener("change", syncSave);
    automation.addEventListener("change", syncSave);
  }
  host.body.append(
    h("h1", { class: "sr-only" }, "General"),
    h("p", { class: "meta" }, "Configure general preferences for TowaFlow."),
    fieldRow({
      id: "sp-language",
      name: "language",
      label: "Language",
      input: language,
      hint: "The language of TowaFlow. It is only stored for now: the screens are in English.",
    }),
    automationSection,
    saveBtn ? formActions(saveBtn) : h("p", { class: "meta" }, "This credential does not allow changing this."),
  );
}

export async function runtimeSettingsContent(host) {
  const current = await api("GET", "/system/settings/runtime");
  if (!host.alive("runtime")) return;
  const savedMax = String(current.max_concurrent_runs ?? RUNTIME_DEFAULTS.max_concurrent_runs);
  const savedTimeout = String(current.background_wait_timeout_sec ?? RUNTIME_DEFAULTS.background_wait_timeout_sec);
  const maxRuns = h("input", { id: "sr-max-runs", type: "number", min: "1", max: "10", step: "1", value: savedMax });
  const bgTimeout = h("input", { id: "sr-bg-timeout", type: "number", min: "1", max: "86400", step: "1", value: savedTimeout });
  const field = (caption, name, id, control, hint) => h("div", { class: "field", "data-field": name }, h("label", { for: id }, caption), control, h("span", { class: "ds" }, hint));
  const payload = () => ({
    max_concurrent_runs: Number.parseInt(maxRuns.value, 10),
    background_wait_timeout_sec: Number.parseInt(bgTimeout.value, 10),
  });
  const isDirty = () => maxRuns.value !== savedMax || bgTimeout.value !== savedTimeout;
  const isAtDefaults = () => maxRuns.value === String(RUNTIME_DEFAULTS.max_concurrent_runs)
    && bgTimeout.value === String(RUNTIME_DEFAULTS.background_wait_timeout_sec);
  const saveBtn = h("button", { class: "btn primary", type: "button", disabled: true, onclick: async (event) => {
    if (!isDirty()) return;
    const saved = await attemptForm(event.currentTarget, () => api("PATCH", "/system/settings/runtime", payload()));
    if (!saved) return;
    toast("Runtime settings saved");
    await host.go("runtime");
  } }, "Save");
  const resetBtn = h("button", { class: "btn", type: "button", disabled: isAtDefaults(), onclick: () => {
    maxRuns.value = String(RUNTIME_DEFAULTS.max_concurrent_runs);
    bgTimeout.value = String(RUNTIME_DEFAULTS.background_wait_timeout_sec);
    syncButtons();
  } }, "Reset to defaults");
  const syncButtons = () => {
    saveBtn.disabled = !isDirty();
    resetBtn.disabled = isAtDefaults();
  };
  for (const input of [maxRuns, bgTimeout]) {
    input.addEventListener("input", syncButtons);
    input.addEventListener("change", syncButtons);
  }
  host.body.append(
    h("h1", { class: "sr-only" }, "Runtime"),
    h("p", { class: "meta" }, "Configure runtime settings for TowaFlow."),
    field("Max concurrent runs", "max_concurrent_runs", "sr-max-runs", maxRuns, "Maximum number of Chats and Queues executing at the same time (1–10, default 4). ACP session pool size scales automatically."),
    field("Background wait timeout (seconds)", "background_wait_timeout_sec", "sr-bg-timeout", bgTimeout, "Maximum time to wait for background commands to finish before timing out (1–86400, default 3600)."),
    formActions(saveBtn, resetBtn),
  );
}
