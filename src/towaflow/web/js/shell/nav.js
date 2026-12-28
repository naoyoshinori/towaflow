import { h, icon } from "../ui/dom.js";

/**
 * Top-level navigation link row in the left panel.
 * @param {string} href
 * @param {string} text
 * @param {boolean} current
 * @param {keyof typeof import("../ui/dom.js").ICONS | null} [iconName]
 * @returns {HTMLAnchorElement}
 */
export function navLink(href, text, current, iconName = null, className = "") {
  return h(
    "a",
    { href, class: ["nav-row", className].filter(Boolean).join(" "), title: text, "aria-current": current ? "page" : null },
    iconName ? icon(iconName) : null,
    h("span", { class: "lbl", "data-testid": "nav-label" }, text),
  );
}

/**
 * List item row in the left panel (`role="listitem"`).
 * @param {{
 *   href: string,
 *   text: string,
 *   current?: boolean,
 *   icon?: keyof typeof import("../ui/dom.js").ICONS | null,
 *   flat?: boolean,
 *   alsoCurrent?: string | null,
 *   prefix?: Node | null,
 *   suffix?: Node | null,
 *   actions?: Node | null,
 * }} options
 * @returns {HTMLElement}
 */
export function navItem({
  href,
  text,
  current = false,
  icon: iconName = null,
  flat = false,
  alsoCurrent = null,
  prefix = null,
  suffix = null,
  actions = null,
}) {
  return h(
    "div",
    { role: "listitem", class: "nav-row nav-row--item" },
    h(
      "a",
      {
        href,
        class: flat ? "nav-row-link nav-row-link--flat" : "nav-row-link",
        title: flat ? text : null,
        "aria-current": current ? "page" : null,
        "data-also-current": alsoCurrent,
      },
      iconName ? icon(iconName) : null,
      prefix,
      h("span", { class: flat ? "lbl" : "t" }, text),
      suffix,
    ),
    actions,
  );
}

/**
 * Group of nav items with `role="list"`.
 * @param {Array<Node | null | undefined | false>} rows
 * @returns {HTMLElement | null}
 */
export function navSubgroup(rows) {
  const kept = rows.filter(Boolean);
  return kept.length ? h("div", { class: "nav-subgroup", role: "list" }, ...kept) : null;
}

/**
 * Section container in the left panel with optional title.
 * @param {{
 *   title?: string | null,
 *   items: Array<Node | null | undefined | false>,
 *   className?: string,
 * }} options
 * @returns {HTMLElement | null}
 */
export function navSection({ title = null, items, className = "" }) {
  const kept = items.filter(Boolean);
  if (!kept.length) return null;
  return h(
    "div",
    { class: ["nav-section", className].filter(Boolean).join(" ") },
    title ? h("div", { class: "nav-section-title lbl", "data-testid": "nav-section-title" }, title) : null,
    ...kept,
  );
}

/** @param {string} key */
function foldKey(key) {
  return `towaflow.fold.${key}`;
}

/** @param {string} key */
function isFolded(key) {
  try {
    return localStorage.getItem(foldKey(key)) === "1";
  } catch (_) {
    return false;
  }
}

/**
 * Collapsible section in the left panel (e.g. Pinned, Chats, Queues).
 * @param {{
 *   key: string,
 *   title: string,
 *   icon: keyof typeof import("../ui/dom.js").ICONS,
 *   list: HTMLElement,
 *   className?: string,
 * }} options
 * @returns {HTMLElement}
 */
export function navFoldGroup({ key, title, icon: iconName, list, className = "" }) {
  const section = h("div", { class: `nav-group nav-group--lists ${className}`.trim(), "data-testid": "nav-group" });
  const head = h(
    "button",
    {
      type: "button",
      class: "nav-row nav-section-head fold-head",
      title,
      onclick: () => {
        const folded = !section.classList.contains("folded");
        section.classList.toggle("folded", folded);
        head.setAttribute("aria-expanded", String(!folded));
        try {
          localStorage.setItem(foldKey(key), folded ? "1" : "0");
        } catch (_) {
          /* storage may be blocked */
        }
      },
    },
    icon(iconName),
    h("span", { class: "left-label lbl", "data-testid": "nav-label" }, title),
    h("span", { class: "fold-arrow lbl", "data-testid": "fold-arrow" }, icon("chevron")),
  );
  const folded = isFolded(key);
  section.classList.toggle("folded", folded);
  head.setAttribute("aria-expanded", String(!folded));
  section.append(head, list);
  return section;
}

export function navActionRow({ href = null, text, current = false, onclick = null }) {
  const control = href
    ? h("a", { href, class: "nav-row-link nav-row-action", "aria-current": current ? "page" : null }, text)
    : h("button", { type: "button", class: "nav-row-link nav-row-action", onclick }, text);
  return h("div", { role: "listitem", class: "nav-row nav-row--sub" }, control);
}

/**
 * Section with a picker button (used for Current workspace in Settings).
 * @param {{
 *   title: string,
 *   label: string,
 *   icon: keyof typeof import("../ui/dom.js").ICONS,
 *   ariaLabel: string,
 *   onPick: (anchor: HTMLElement) => void,
 *   items?: HTMLElement[],
 *   className?: string,
 * }} options
 * @returns {HTMLElement | null}
 */
export function navPicker({ title, label, icon: iconName, ariaLabel, onPick, items = [], className = "" }) {
  const button = h(
    "button",
    {
      type: "button",
      class: "nav-row nav-section-head nav-head--picker",
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      title: ariaLabel,
      "aria-label": ariaLabel,
      onclick: (/** @type {MouseEvent} */ e) => {
        e.stopPropagation();
        onPick(/** @type {HTMLElement} */ (e.currentTarget));
      },
    },
    icon(iconName),
    h("span", { class: "left-label lbl", "data-testid": "nav-label" }, label),
    h("span", { class: "nav-flyout-arrow lbl", "aria-hidden": "true" }, icon("chevron")),
  );
  return navSection({ title, items: [button, ...items], className });
}
