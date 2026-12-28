import { confirmDialog } from "./dialog.js";
import { h, icon } from "./dom.js";
import { renderMarkdown } from "./markdown.js";

/**
 * Shared 2-tier Markdown document card (Preview / Edit / Delete icon actions + permanent Save)
 * used by Settings → Instructions (AGENTS.md) and Settings → Memory.
 *
 * @param {{
 *   icon: keyof typeof import("./dom.js").ICONS,
 *   title: string,
 *   titleMono?: boolean,
 *   titleTooltip?: string,
 *   content: string,
 *   hasDocument?: boolean,
 *   mayWrite: boolean,
 *   readOnly?: boolean,
 *   textareaId?: string,
 *   textareaLabel: string,
 *   placeholder?: string,
 *   saveId?: string,
 *   emptyMessage: string,
 *   emptyActionLabel: string,
 *   deleteLabel?: string,
 *   deleteDisabled?: () => boolean,
 *   onDelete?: () => void,
 *   extraActions?: () => (HTMLElement | null)[],
 *   onSave: (value: string) => Promise<boolean | void> | boolean | void,
 *   onInput?: (value: string) => void,
 *   onStateChange?: (state: { active: boolean, mode: "preview" | "edit" }) => void,
 * }} options
 */
export function createDocCard(options) {
  const readOnly = Boolean(options.readOnly);
  let content = options.content || "";
  let hasSavedDocument = readOnly || (options.hasDocument !== undefined ? Boolean(options.hasDocument) : Boolean(content.trim()));
  let active = hasSavedDocument;
  let mode = /** @type {"preview" | "edit"} */ ("preview");
  /** @type {HTMLTextAreaElement | null} */
  let draft = null;
  let titleText = options.title;
  let titleTooltip = options.titleTooltip ?? options.title;
  let emptyMessage = options.emptyMessage;
  let emptyActionLabel = options.emptyActionLabel;

  const titleEl = h(
    "span",
    { class: `doc-card-title${options.titleMono ? " is-mono" : ""}`, "data-testid": "doc-card-title", title: titleTooltip },
    titleText,
  );
  const titleBadgeHost = h("span", { class: "doc-card-title-badges", hidden: true });
  const metaHost = h("div", { class: "doc-card-meta" });
  const actionsHost = h("div", { class: "doc-card-actions" });
  const header = h(
    "div",
    { class: "doc-card-head", "data-testid": "doc-card-head" },
    h("div", { class: "doc-card-title-group" }, icon(options.icon), titleEl, titleBadgeHost),
    h("div", { class: "doc-card-head-right" }, metaHost, actionsHost),
  );

  const banner = h("div", { class: "doc-card-banner", role: "status", hidden: true });
  const body = h("div", { class: "doc-card-body", "data-testid": "doc-card-body" });
  const statusLeft = h("div", { class: "doc-card-status-left" });
  const statusRight = h("div", { class: "doc-card-status-right" });
  const statusBar = h("div", { class: "doc-card-foot", "data-testid": "doc-card-foot", hidden: true }, statusLeft, statusRight);
  const card = h("div", { class: "doc-card", "data-testid": "doc-card" }, header, banner, body, statusBar);

  const note = h("p", { class: "doc-card-note ds", hidden: true });
  const foot = h("div", { class: "form-actions doc-card-actions-bar", "data-testid": "doc-card-actions", hidden: true });
  const el = h("div", { class: "doc-card-wrap" }, card, note, foot);

  const isDirty = () => draft !== null && draft.value !== content;
  const isEditing = () => active && mode === "edit";
  const isActive = () => active;
  const getDraftValue = () => (draft ? draft.value : content);

  const canCancel = () => isDirty() || mode === "edit" || !hasSavedDocument;

  const paintSave = () => {
    const saveBtn = foot.querySelector("button.primary");
    if (saveBtn instanceof HTMLButtonElement) saveBtn.disabled = !isDirty();
    const cancelBtn = foot.querySelector('button[data-action="doc-cancel"]');
    if (cancelBtn instanceof HTMLButtonElement) cancelBtn.disabled = !canCancel();
  };

  function ensureDraft() {
    if (draft) return draft;
    draft = /** @type {HTMLTextAreaElement} */ (h("textarea", {
      id: options.textareaId || null,
      class: `doc-card-editor${readOnly ? " is-readonly" : ""}`,
      "aria-label": options.textareaLabel,
      placeholder: options.placeholder || null,
      spellcheck: readOnly ? "false" : "true",
      ...(readOnly ? { readonly: true } : {
        oninput: () => {
          paintSave();
          options.onInput?.(draft.value);
        },
      }),
    }));
    draft.value = content;
    return draft;
  }

  function selectEdit() {
    if (!options.mayWrite && !readOnly) return;
    const fresh = !draft;
    ensureDraft();
    active = true;
    mode = "edit";
    paint();
    options.onStateChange?.({ active, mode });
    if (draft) {
      draft.focus({ preventScroll: true });
      if (fresh) {
        try { draft.setSelectionRange(0, 0); } catch (_) { /* ignore */ }
      }
    }
  }

  function selectPreview() {
    if (!active) return;
    mode = "preview";
    paint();
    options.onStateChange?.({ active, mode });
  }

  function leave({ nextActive = hasSavedDocument } = {}) {
    draft = null;
    active = nextActive;
    mode = "preview";
    paint();
    options.onStateChange?.({ active, mode });
  }

  function cancel() {
    if (!canCancel()) return;
    if (isDirty()) {
      confirmDialog("Discard unsaved changes?", () => leave({ nextActive: hasSavedDocument }), {
        ok: "Discard",
        tone: "danger",
      });
    } else {
      leave({ nextActive: hasSavedDocument });
    }
  }

  function paint() {
    el.classList.toggle("is-active", active);
    card.classList.toggle("is-editing", active && mode === "edit");
    titleEl.textContent = titleText;
    titleEl.title = titleTooltip;

    // Header right actions: Preview / Edit / Delete icon buttons (matching Chat Instruction bar & Knowledge modal)
    const actionNodes = [];
    if ((options.mayWrite || readOnly) && active) {
      const editLabel = readOnly ? "Source (read-only)" : "Edit";
      actionNodes.push(
        h("button", {
          type: "button",
          class: `iconbtn small doc-card-action${mode === "preview" ? " is-active" : ""}`,
          title: "Preview",
          "aria-label": "Preview",
          "aria-pressed": String(mode === "preview"),
          onclick: selectPreview,
        }, icon("eye")),
        h("button", {
          type: "button",
          class: `iconbtn small doc-card-action${mode === "edit" ? " is-active" : ""}`,
          title: editLabel,
          "aria-label": editLabel,
          "aria-pressed": String(mode === "edit"),
          onclick: selectEdit,
        }, icon("edit")),
      );
      if (options.mayWrite && !readOnly && options.onDelete) {
        const deleteLabel = options.deleteLabel || "Delete";
        actionNodes.push(h("button", {
          type: "button",
          class: "iconbtn small danger doc-card-action",
          title: deleteLabel,
          "aria-label": deleteLabel,
          disabled: Boolean(options.deleteDisabled?.()),
          onclick: () => options.onDelete(),
        }, icon("trash")));
      }
    }
    if (options.extraActions) {
      actionNodes.push(...options.extraActions().filter(Boolean));
    }
    actionsHost.replaceChildren(...actionNodes);

    // Card body
    if (!active) {
      const actionBtn = options.mayWrite
        ? h("button", { type: "button", class: "btn flat small doc-card-empty-action", onclick: selectEdit }, emptyActionLabel)
        : null;
      body.replaceChildren(h(
        "div",
        { class: "doc-card-empty" },
        h("p", { class: "doc-card-empty-msg" }, emptyMessage),
        actionBtn,
      ));
    } else if (mode === "edit") {
      const area = ensureDraft();
      if (body.firstChild !== area) body.replaceChildren(area);
    } else {
      const value = draft ? draft.value : content;
      body.replaceChildren(
        value.trim()
          ? h("div", { class: "doc-card-markdown", "data-testid": "doc-card-markdown" }, renderMarkdown(value))
          : h("div", { class: "doc-card-empty" }, h("p", { class: "doc-card-empty-msg" }, readOnly ? emptyMessage : "Nothing to preview yet.")),
      );
    }

    // Bottom Save / Cancel bar (visible in document state; Save disabled when clean)
    if (options.mayWrite && !readOnly && active) {
      foot.replaceChildren(
        h("button", {
          type: "button",
          class: "btn primary",
          id: options.saveId || null,
          disabled: !isDirty(),
          onclick: () => options.onSave(getDraftValue()),
        }, "Save"),
        h("button", {
          type: "button",
          class: "btn",
          "data-action": "doc-cancel",
          disabled: !canCancel(),
          onclick: cancel,
        }, "Cancel"),
      );
      foot.hidden = false;
    } else {
      foot.replaceChildren();
      foot.hidden = true;
    }
  }

  return {
    el,
    card,
    banner,
    metaHost,
    note,
    foot,
    startEdit: selectEdit,
    selectPreview,
    leave,
    paint,
    paintSave,
    isDirty,
    isEditing,
    isActive,
    getDraftValue,
    /** @param {string | null | undefined} next @param {{ resetDraft?: boolean, nextActive?: boolean }} [options] */
    setContent(next, { resetDraft = false, nextActive } = {}) {
      const nextValue = next || "";
      if (readOnly && !resetDraft && nextActive === undefined && nextValue === content) return;
      content = nextValue;
      if (resetDraft) draft = null;
      if (readOnly && draft) {
        const scrollTop = draft.scrollTop;
        draft.value = content;
        draft.scrollTop = scrollTop;
      }
      if (nextActive !== undefined) {
        hasSavedDocument = Boolean(nextActive);
        active = hasSavedDocument;
      } else if (readOnly || content.trim()) {
        hasSavedDocument = true;
        active = true;
      }
      paint();
    },
    setTitle(nextTitle, nextTooltip = nextTitle) {
      titleText = nextTitle;
      titleTooltip = nextTooltip;
      titleEl.textContent = titleText;
      titleEl.title = titleTooltip;
    },
    setEmptyCopy({ message, actionLabel }) {
      if (message !== undefined) emptyMessage = message;
      if (actionLabel !== undefined) emptyActionLabel = actionLabel;
    },
    setTitleBadge(...nodes) {
      const kept = nodes.filter(Boolean);
      titleBadgeHost.replaceChildren(...kept);
      titleBadgeHost.hidden = !kept.length;
    },
    setMeta(...nodes) {
      metaHost.replaceChildren(...nodes.filter(Boolean));
    },
    setStatus(left = null, right = null) {
      const leftNodes = Array.isArray(left) ? left.filter(Boolean) : (left ? [left] : []);
      const rightNodes = Array.isArray(right) ? right.filter(Boolean) : (right ? [right] : []);
      statusLeft.replaceChildren(...leftNodes);
      statusRight.replaceChildren(...rightNodes);
      statusBar.hidden = !leftNodes.length && !rightNodes.length;
    },
    setBanner(...nodes) {
      const kept = nodes.filter(Boolean);
      banner.replaceChildren(...kept);
      banner.hidden = !kept.length;
    },
    setNote(text, className = "doc-card-note ds") {
      note.className = className;
      note.textContent = text || "";
      note.hidden = !text;
    },
  };
}

/**
 * Unified 2-tier card for unconfigured/error states (e.g. AGENTS.md without a work directory),
 * sharing the exact same --wash header + --card white body as createDocCard.
 *
 * @param {{
 *   icon: keyof typeof import("./dom.js").ICONS,
 *   title: string,
 *   message: string,
 *   action?: HTMLElement | null,
 *   note?: string,
 * }} options
 */
export function renderDocNoticeCard({ icon: iconName, title, message, action = null, note = "" }) {
  const card = h(
    "div",
    { class: "doc-card", "data-testid": "doc-card" },
    h(
      "div",
      { class: "doc-card-head", "data-testid": "doc-card-head" },
      h("div", { class: "doc-card-title-group" }, icon(iconName), h("span", { class: "doc-card-title", "data-testid": "doc-card-title" }, title)),
    ),
    h(
      "div",
      { class: "doc-card-body" },
      h(
        "div",
        { class: "doc-card-empty" },
        h("p", { class: "doc-card-empty-msg" }, message),
        action,
      ),
    ),
  );
  const noteEl = note ? h("p", { class: "doc-card-note ds" }, note) : null;
  return h("div", { class: "doc-card-wrap" }, card, noteEl);
}
