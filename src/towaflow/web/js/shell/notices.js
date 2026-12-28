import { ago, when } from "../core/format.js";
import { h, setToastSink } from "../ui/dom.js";
import { SEVERITY, sortPopups } from "./notifications-logic.js";

// Shared two-row notification card DOM (severity + time above message text) used by both the bell dropdown and floating stack.
/**
 * @param {{
 *   tag?: "div" | "li",
 *   className?: string,
 *   attrs?: Record<string, any>,
 *   severity?: string,
 *   text?: string,
 *   createdAtIso?: string | null,
 *   href?: string | null,
 *   onClick?: ((e: MouseEvent) => void) | null,
 *   closeButton?: HTMLElement | null,
 * }} opts
 */
export function renderNotificationCard({
  tag = "div",
  className = "",
  attrs = {},
  severity = "info",
  text = "",
  createdAtIso = null,
  href = null,
  onClick = null,
  closeButton = null,
}) {
  const exact = createdAtIso ? when(createdAtIso) : "—";
  const head = h(
    "span",
    { class: "notif-head" },
    h("span", { class: `notif-sev ${severity}` }, SEVERITY[severity] || severity),
    createdAtIso ? h("span", { class: "notif-time", title: exact === "—" ? null : exact }, ago(createdAtIso)) : null,
  );
  const body = [
    head,
    h("span", { class: "notif-text" }, text),
  ];
  const main = href
    ? h("a", { class: "notif-main", href, onclick: onClick || undefined }, ...body)
    : onClick
      ? h("a", { class: "notif-main", href: "#", onclick: (e) => { e.preventDefault(); onClick(e); } }, ...body)
      : h("div", { class: "notif-main" }, ...body);
  return h(tag, { class: className, ...attrs }, main, closeButton);
}

// Floating notification cards under the bell (top right of the center stage):
// server disconnect pinned at the top, followed by active state notices, newly arrived event notices,
// and ephemeral action toasts, ordered newest first. Hidden while the bell list is open.
const entries = new Map();
let host = null;
let suspended = false;
let serverClosed = false;

export function setPopupHost(element) { host = element; paint(); }

export function setPopupsSuspended(flag) {
  suspended = Boolean(flag);
  paint();
}

function paint() {
  if (!host) return;
  const items = sortPopups(entries.values());
  host.hidden = suspended || items.length === 0;
  const one = (item) => {
    const severity = item.severity || "info";
    const closeFloating = () => {
      item.onClose?.();
      remove(item.key);
    };
    const closeButton = item.dismissible === false
      ? null
      : h("button", {
        type: "button",
        class: "iconbtn small notif-dismiss",
        "data-testid": "popup-close",
        title: item.closeTitle || "Close",
        "aria-label": item.closeLabel || `Close: ${item.text}`,
        onclick: () => {
          if (item.onDismiss) {
            item.onDismiss();
          } else {
            closeFloating();
          }
        },
      }, "×");
    return renderNotificationCard({
      tag: "div",
      className: `notif popup-note ${severity}`,
      attrs: {
        "data-testid": "popup-notice",
        role: severity === "error" ? "alert" : "status",
      },
      severity,
      text: item.text,
      createdAtIso: item.createdAtIso || null,
      href: item.href || null,
      onClick: item.href ? closeFloating : item.onOpen ? () => { closeFloating(); item.onOpen(); } : null,
      closeButton,
    });
  };
  host.replaceChildren(...items.map(one));
}

export function remove(key) {
  const item = entries.get(key);
  if (!item) return;
  clearTimeout(item.timer);
  entries.delete(key);
  paint();
}

// Ephemeral notice (action toast or newly arrived event): auto-hides after `ms`.
export function showTemp(item, ms) {
  remove(item.key);
  const entry = { ...item, tone: "temp" };
  entry.timer = setTimeout(() => remove(item.key), ms);
  entries.set(item.key, entry);
  paint();
}

// Active state notices: replace the current set of state entries.
export function setStatePopups(items) {
  const keys = new Set(items.map((item) => item.key));
  for (const [key, entry] of entries) if (entry.tone === "state" && !keys.has(key)) entries.delete(key);
  for (const item of items) entries.set(item.key, { ...item, tone: "state" });
  paint();
}

export function setServerPopup(text) {
  if (!text) {
    serverClosed = false;
    entries.delete("server");
  } else if (!serverClosed) {
    entries.set("server", {
      key: "server",
      tone: "server",
      severity: "error",
      text,
      createdAt: Date.now(),
      onClose: () => { serverClosed = true; },
    });
  }
  paint();
}

// Action results (dom.js toast) render in the same floating area under the bell when a shell is mounted.
let counter = 0;
setToastSink((message, bad, ms) => {
  if (!host?.isConnected) return false;
  showTemp({
    key: `toast:${++counter}`,
    severity: bad ? "error" : "info",
    text: message,
    createdAt: Date.now(),
  }, ms);
  return true;
});
