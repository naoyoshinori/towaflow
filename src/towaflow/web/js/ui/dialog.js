import { h, hasOpenPopup } from "./dom.js";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusableInside(container) {
  return [...container.querySelectorAll(FOCUSABLE)].filter((el) => el instanceof HTMLElement && !el.hidden && el.offsetParent !== null);
}

/**
 * Shared modal dialog primitive with backdrop, Escape handling, focus trap, and focus restoration.
 * Set `dismissible: false` for blocking modals that ignore backdrop clicks and Escape.
 *
 * @param {{
 *   className?: string,
 *   ariaLabel?: string,
 *   backdropTestId?: string | null,
 *   dismissible?: boolean,
 *   onBackdrop?: (() => void) | null,
 *   onEscape?: (() => void) | null,
 *   onClose?: (() => void) | null,
 * }} [options]
 */
export function openDialog({
  className = "panel dialog",
  ariaLabel = "Dialog",
  backdropTestId = null,
  dismissible = true,
  onBackdrop = null,
  onEscape = null,
  onClose = null,
} = {}) {
  const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  let closed = false;
  let mounted = false;

  const dialog = h("div", { class: className, role: "dialog", "aria-modal": "true", "aria-label": ariaLabel });
  const back = h("div", {
    class: "overlay",
    ...(backdropTestId ? { "data-testid": backdropTestId } : {}),
    onclick: (e) => {
      if (e.target !== back || !dismissible) return;
      if (onBackdrop) onBackdrop();
      else close();
    },
  }, dialog);

  const onKey = (e) => {
    if (!back.isConnected) return;
    // Only the top-most open dialog handles Escape / Tab trap.
    const overlays = document.querySelectorAll("body > .overlay");
    if (overlays[overlays.length - 1] !== back) return;

    if (e.key === "Escape") {
      if (hasOpenPopup()) return;
      e.preventDefault();
      e.stopPropagation();
      if (!dismissible) return;
      if (onEscape) onEscape();
      else close();
      return;
    }

    if (e.key === "Tab") {
      const items = focusableInside(dialog);
      if (!items.length) {
        e.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last || !dialog.contains(active)) {
        e.preventDefault();
        first.focus();
      }
    }
  };

  const mount = () => {
    if (mounted || closed) return;
    mounted = true;
    document.body.append(back);
    document.addEventListener("keydown", onKey, true);
  };

  const close = () => {
    if (closed) return;
    closed = true;
    document.removeEventListener("keydown", onKey, true);
    back.remove();
    if (previousFocus && previousFocus.isConnected) previousFocus.focus();
    onClose?.();
  };

  return { dialog, back, mount, close };
}

// The one confirmation of the screens (the browser's confirm() is not used): a small modal with the message. `onOk` runs
// when the person confirms; the dialog closes then, except when `onOk` (it may be async) returns false: it stays open.
// `title` and `ok` name the dialog and its button (default "Confirm" and "OK").
/**
 * @param {string} message
 * @param {() => any} onOk
 * @param {{ detail?: string | null, title?: string, ok?: string, tone?: "primary" | "danger" }} [options]
 */
export function confirmDialog(message, onOk, { detail = null, title = "Confirm", ok = "OK", tone = "primary" } = {}) {
  const modal = openDialog({ className: "panel dialog confirm-dialog", ariaLabel: title });
  const cancelBtn = h("button", { type: "button", class: "btn", onclick: modal.close }, "Cancel");
  const okBtn = h("button", {
    type: "button",
    class: tone === "danger" ? "btn danger" : "btn primary",
    onclick: async () => { if (await onOk() !== false) modal.close(); },
  }, ok);
  modal.dialog.append(
    h("div", { class: "panel-body" },
      h("p", { class: "confirm-title", "data-testid": "confirm-title" }, message),
      detail ? h("p", { class: "confirm-detail", "data-testid": "confirm-detail" }, detail) : null,
      h("div", { class: "confirm-actions" }, cancelBtn, okBtn)),
  );
  modal.mount();
  cancelBtn.focus();
  return modal.close;
}
