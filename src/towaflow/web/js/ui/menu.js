import { pauseRefreshes, resumeRefreshes } from "../core/events.js";
import { h } from "./dom.js";
import { icon } from "./icons.js";

// ---- popup menu: one menu for the whole UI --------------------------------------------------------------
// The menu is drawn in a layer of its own on <body>, so no scrolling or clipping ancestor can hide it. The root list is
// placed once, from the click point (or the button): its top left corner is the point, and it flips left of it and above
// it where the right side or the bottom would leave the window. An item with `children` opens that list as a box of its
// own (and a child item may have children, to any depth), placed beside its parent list and level with its parent row;
// opening or closing a submenu never moves a list that is already open. It closes on an outside click, Escape, scrolling,
// resizing and choosing a leaf item. ↑ ↓ Home End move inside the list that has focus; → opens the submenu of the row and
// enters it, and ← closes the list and returns to its parent row.
let openPopup = null;

export function closePopup() { openPopup?.close(); }

/**
 * @param {Node | null} container
 * @returns {boolean}
 */
export function isMenuOpenIn(container) {
  return Boolean(openPopup && container && container.contains(openPopup.anchor));
}

/** @param {() => void} fn */
export function onPopupClose(fn) {
  if (!openPopup) return;
  openPopup.onClose.push(fn);
}

const POPUP_MARGIN = 8;

// The root list: at the point (or under the anchor), flipped left / up where it does not fit; always inside the window.
function placeRoot(layer, anchor, point) {
  const box = anchor.getBoundingClientRect();
  const x = point ? point.x : box.left;
  const y = point ? point.y : box.bottom;
  const width = layer.offsetWidth;
  const height = layer.offsetHeight;
  const left = x + width <= window.innerWidth - POPUP_MARGIN ? x : x - width;
  const flipY = point?.flipY ?? y;
  const top = y + height <= window.innerHeight - POPUP_MARGIN ? y : flipY - height;
  layer.style.maxHeight = `${window.innerHeight - 2 * POPUP_MARGIN}px`;
  layer.style.left = `${Math.max(POPUP_MARGIN, Math.min(left, window.innerWidth - width - POPUP_MARGIN))}px`;
  layer.style.top = `${Math.max(POPUP_MARGIN, Math.min(top, window.innerHeight - layer.offsetHeight - POPUP_MARGIN))}px`;
}

// A submenu: right of its parent list (left where there is no room), its top on the parent row (its bottom where there is no room).
function placeSub(box, parentRect, rowRect) {
  box.style.maxHeight = `${window.innerHeight - 2 * POPUP_MARGIN}px`;
  const width = box.offsetWidth;
  const height = box.offsetHeight;
  const cs = getComputedStyle(box);
  const topPad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.borderTopWidth) || 0);
  const bottomPad = (parseFloat(cs.paddingBottom) || 0) + (parseFloat(cs.borderBottomWidth) || 0);
  const left = parentRect.right + width <= window.innerWidth - POPUP_MARGIN ? parentRect.right : parentRect.left - width;
  const alignedTop = rowRect.top - topPad;
  const top = alignedTop + height <= window.innerHeight - POPUP_MARGIN ? alignedTop : rowRect.bottom + bottomPad - height;
  box.style.left = `${Math.max(POPUP_MARGIN, Math.min(left, window.innerWidth - width - POPUP_MARGIN))}px`;
  box.style.top = `${Math.max(POPUP_MARGIN, Math.min(top, window.innerHeight - height - POPUP_MARGIN))}px`;
}

// One row. `branch` is a parent item: it shows its children instead of closing the menu.
// Items with `href` (when enabled and not a branch) render as `<a role="menuitem">` for native tab/link affordances.
function menuButton(item, branch) {
  const marked = item.current === true || item.current === false;
  const cls = [item.danger ? "danger-item" : "", item.current ? "current" : ""].filter(Boolean).join(" ");
  const isLink = Boolean(item.href && !item.disabled && !branch);
  const props = isLink
    ? { href: item.href, role: "menuitem", class: cls || null, "aria-label": item.text, "aria-current": item.current ? "true" : null }
    : { type: "button", role: "menuitem", class: cls || null, disabled: item.disabled ? true : null, "aria-label": item.text,
        "aria-current": item.current ? "true" : null, "aria-haspopup": branch ? "menu" : null };
  return h(isLink ? "a" : "button", props, h("span", { class: "menu-label" },
    marked ? h("span", { class: "menu-mark", "aria-hidden": "true" }, item.current ? icon("check") : null) : null,
    item.icon ? icon(item.icon) : null,
    h("span", null, item.text)),
  item.meta ? h("span", { class: "menu-meta" }, item.meta) : null,
  branch ? h("span", { class: "menu-arrow", "aria-hidden": "true" }, "›") : null);
}

// items: [{ text, danger?, disabled?, onclick?, icon?, meta?, current?, dividerBefore?, children? }]
// `children` is the same shape and may nest to any depth. `label` names the whole menu for assistive tech.
/**
 * @param {HTMLElement} anchor
 * @param {Array<Record<string, any>>} items
 * @param {{ label?: string | null, point?: { x: number, y: number, flipY?: number } | null, className?: string | null }} [options]
 */
export function openPopupMenu(anchor, items, { label = null, point = null, className = null } = {}) {
  closePopup();
  const layer = h("div", { class: ["menu popup", className].filter(Boolean).join(" "), role: "menu", "aria-label": label });
  // levels[n]: the list n levels down (0 is the root list); `parentRow` is the row that opened it.
  /** @type {Array<{ col: HTMLElement, box: HTMLElement, parentRow: HTMLElement | null }>} */
  const levels = [];
  const rowInfo = new Map();  // row -> { level, item }
  let hideTimer = null;
  const cancelHide = () => { if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; } };
  const closeFrom = (level) => {
    cancelHide();
    while (levels.length > level) {
      const gone = levels.pop();
      gone.col.remove();
      const opener = gone.parentRow;
      if (opener) { opener.classList.remove("active"); opener.setAttribute("aria-expanded", "false"); }
    }
  };
  const columnOf = (list, level, parentRow) => {
    const col = h("div", { class: "menu-col " + (level === 0 ? "menu-parents" : "menu-children"), role: "group" });
    col.addEventListener("mouseenter", cancelHide);  // a slanted move from a row to its submenu keeps it open
    for (const item of list) {
      if (item.dividerBefore) col.append(h("div", { class: "menu-divider", role: "separator" }));
      const branch = Boolean(item.children?.length);
      const row = menuButton(item, branch);
      rowInfo.set(row, { level, item });
      if (branch) {
        const open = () => openLevel(level + 1, item.children, row);
        row.addEventListener("mouseenter", open);
        row.addEventListener("click", open);
      } else {
        row.addEventListener("mouseenter", () => { cancelHide(); hideTimer = setTimeout(() => closeFrom(level + 1), 150); });
        row.addEventListener("click", (event) => {
          const e = /** @type {MouseEvent} */ (event);
          if (item.href && !item.disabled) {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
            if (item.onclick) e.preventDefault();
            close(false, item.onclick ? () => item.onclick() : null);
            return;
          }
          close(false, item.onclick ? () => item.onclick() : null);
        });
      }
      col.append(row);
    }
    levels[level] = { col, box: level === 0 ? layer : col, parentRow };
    return col;
  };
  function openLevel(level, list, parentRow) {
    cancelHide();
    if (levels[level]?.parentRow === parentRow) return;
    closeFrom(level);
    parentRow.classList.add("active");
    parentRow.setAttribute("aria-expanded", "true");
    const col = columnOf(list, level, parentRow);
    layer.append(col);
    placeSub(col, levels[level - 1].box.getBoundingClientRect(), parentRow.getBoundingClientRect());
  }
  layer.append(columnOf(items, 0, null));
  document.body.append(layer);
  anchor.setAttribute("aria-expanded", "true");
  placeRoot(layer, anchor, point);  // once: opening or closing a submenu never moves it

  const enabledIn = (col) => [...col.querySelectorAll(":scope > button:not(:disabled), :scope > a[role=\"menuitem\"]")];
  const focusIn = (col, index) => {
    const list = enabledIn(col);
    if (list.length) list[(index + list.length) % list.length].focus();
  };
  const activeColumn = () => levels.map((l) => l.col).reverse().find((col) => col.contains(document.activeElement)) || levels[0].col;
  const onKey = (e) => {
    const col = activeColumn();
    const list = enabledIn(col);
    const at = list.indexOf(document.activeElement);
    const info = rowInfo.get(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); close(true); }
    else if (e.key === "ArrowDown") { e.preventDefault(); focusIn(col, at < 0 ? 0 : at + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); focusIn(col, at < 0 ? -1 : at - 1); }
    else if (e.key === "Home") { e.preventDefault(); focusIn(col, 0); }
    else if (e.key === "End") { e.preventDefault(); focusIn(col, -1); }
    else if (e.key === "ArrowRight" && info?.item.children?.length) {
      e.preventDefault();
      openLevel(info.level + 1, info.item.children, /** @type {HTMLElement} */ (document.activeElement));
      focusIn(levels[info.level + 1].col, 0);
    } else if (e.key === "ArrowLeft" && levels.length > 1) {
      e.preventDefault();
      const level = levels.indexOf(levels.find((l) => l.col === col));
      if (level >= 1) { const back = levels[level].parentRow; closeFrom(level); back?.focus(); }
    } else if (e.key === "Tab") close();
  };
  const onOutside = (e) => { if (!layer.contains(e.target) && !anchor.contains(e.target)) close(); };
  const onAway = (e) => { if (!layer.contains(e.target)) close(); };
  function close(refocus = false, after = null) {
    if (openPopup?.layer !== layer) return;
    cancelHide();
    const callbacks = openPopup.onClose;
    openPopup = null;
    document.removeEventListener("pointerdown", onOutside, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("scroll", onAway, true);
    window.removeEventListener("resize", closePopup);
    layer.remove();
    anchor.setAttribute("aria-expanded", "false");
    if (refocus && anchor.isConnected) anchor.focus();
    try {
      after?.();
    } finally {
      callbacks.forEach((fn) => fn());
      resumeRefreshes();
    }
  }
  document.addEventListener("pointerdown", onOutside, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("scroll", onAway, true);
  window.addEventListener("resize", closePopup);
  pauseRefreshes();
  openPopup = { layer, anchor, close, onClose: [] };
  focusIn(levels[0].col, 0);
}

// A "⋯" button that opens the popup menu. `items` may be a function that returns the items when the menu opens.
/**
 * @param {Array<Record<string, any>> | (() => Array<Record<string, any>>)} items
 * @param {{ ariaLabel?: string, class?: string }} [options]
 * @returns {HTMLElement}
 */
export function moreMenu(items, { ariaLabel = "More actions", class: extra = "btn iconsave" } = {}) {
  const cls = extra ? `${extra} more-btn` : "more-btn";
  return h("button", { class: cls, type: "button", title: "More", "aria-label": ariaLabel, "aria-haspopup": "menu", "aria-expanded": "false",
    onclick: (e) => {
      e.stopPropagation();
      if (e.currentTarget.getAttribute("aria-expanded") === "true") { closePopup(); return; }
      const point = e.detail > 0 || e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : null;
      openPopupMenu(e.currentTarget, typeof items === "function" ? items() : items, { point });
    } }, icon("more"));
}

// A compact menu under a chip or button, flipping above when there is no room below.
/**
 * @param {HTMLElement} anchor
 * @param {Array<Record<string, any>>} items
 * @param {{ label?: string | null, className?: string | null, rowHeight?: number, positionAnchor?: HTMLElement | null }} [options]
 */
export function openChipMenu(anchor, items, { label = null, className = "menu-compact", rowHeight = 28, positionAnchor = null } = {}) {
  const box = (positionAnchor || anchor).getBoundingClientRect();
  const fitsBelow = box.bottom + items.length * rowHeight + 16 <= window.innerHeight - POPUP_MARGIN;
  openPopupMenu(anchor, items, { label, point: { x: box.left, y: fitsBelow ? box.bottom : box.top }, className });
}

// A compact flyout menu beside a sidebar row (slightly overlapping its right edge).
/**
 * @param {HTMLElement} anchor
 * @param {Array<Record<string, any>>} items
 * @param {{ label?: string | null, className?: string | null, overlap?: number }} [options]
 */
export function openFlyoutMenu(anchor, items, { label = null, className = "menu-compact", overlap = 6 } = {}) {
  const box = anchor.getBoundingClientRect();
  openPopupMenu(anchor, items, { label, point: { x: box.right - overlap, y: box.top, flipY: box.bottom }, className });
}
