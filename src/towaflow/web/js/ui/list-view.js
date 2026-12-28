import { api, isAbort } from "../core/api.js";
import { h } from "./dom.js";
import { createFilterBar } from "./filter-bar.js";
import { PAGE_SIZES, cursorQueryOf, filterParams, initialFilter, isInitial, nextSort, pageNumbers, pagerHidden, pageToRetry, queryOf, rangeOf, totalPagesOf } from "./list-logic.js";
import { TRANSIENT_UI_SELECTOR, createDeferredRenderer } from "./redraw-guard.js";

// The shared data list used across screens: a toolbar (search, filters, actions), optional slot between
// toolbar and table (`beforeTable`), a table with optional sortable headers, and either a page-number pager
// (`pagination: "pages"`), a cursor/append "Show more" control (`pagination: "cursor"`), or no pagination
// (`plain: true` / `pagination: "none"`).
//
// config:
//   label          the table's accessible name
//   path()         the list's address (omitted when `fetchPage` handles requests directly)
//   columns        [{ key, title, width, sort, firstOrder, narrow, icon, srTitle, stop, cls, pick, cell(row, tr) }]
//   rowKey(row)    what tells one row from another
//   filters        filter chips under the search field
//   fixed()        query parameters that always go along
//   actions        nodes for the right end of the toolbar
//   beforeTable    optional node or array of nodes inserted between the toolbar and table (tabs, search note, etc.)
//   state          the object that keeps the list's state (created when missing)
//   isSelected(row), onPick(row)   the row shown in the right panel, and what choosing a row does
//   rowAttrs(row)  extra attributes for the <tr>
//   prepare()      awaited together with each load
//   onLoaded(result)   after each load
//   onError(error) optional handler for non-abort load errors (default: rethrow)
//   empty / emptyFound  string or () => string shown when there are no rows
//   plain          short plain array (alias for pagination: "none", hides search/filters/pager)
//   pagination     "pages" (default) | "cursor" | "none"
//   pageSize       initial page size (defaults to PAGE_SIZES[0])
//   fetchPage({ state, append, cursor, page, size, signal })
//                  optional custom fetcher for "cursor" mode returning { items, hasMore, nextCursor?, nextPage? } or null
export function createListView(config) {
  const pagination = config.plain ? "none" : (config.pagination || "pages");
  const isCursor = pagination === "cursor";
  const defaultPageSize = config.pageSize || PAGE_SIZES[0];
  const state = config.state || {};
  Object.assign(state, {
    page: 1, pageSize: defaultPageSize, sort: config.defaultSort, order: config.defaultOrder, q: "", filters: {},
    ...state,
  });
  for (const filter of config.filters || []) if (state.filters[filter.key] === undefined) state.filters[filter.key] = initialFilter(filter);

  let controller = null;
  let inFlight = false;
  let result = { items: [], total: 0, page: state.page, page_size: state.pageSize, total_pages: 0 };
  let hasMore = false;
  let nextCursor = null;
  let nextPage = 1;
  let loaded = false;
  const keyOf = (row) => String(config.rowKey(row));
  const known = new Map();  // every row seen, by key: the right panel may show a row that is not on this page

  const bar = config.plain
    ? ((config.actions && config.actions.length) ? h("div", { class: "data-bar" }, h("div", { class: "data-toolbar plain" }, ...config.actions)) : null)
    : createFilterBar({ state, filters: config.filters, placeholder: config.searchPlaceholder, actions: config.actions,
      onChange: () => { state.page = 1; load(); } }).el;

  const columns = config.columns;
  // A default order that no column stands for (Tasks: pinned first) is reached again by a third click on a column head.
  const columnless = config.columns.some((c) => c.sort === config.defaultSort) ? null : { sort: config.defaultSort, order: config.defaultOrder };
  const colgroup = h("colgroup", null, columns.map((c) => h("col", { style: c.width ? `width: ${c.width}` : null, class: (c.narrow === false ? "narrow-hide " : "") + `col-${c.key}` })));
  const head = h("tr");
  const tbody = h("tbody");
  const hasColumnPicks = columns.some((c) => c.pick);
  const tableBase = config.onPick ? (hasColumnPicks ? "data-table pick-by-cell" : "data-table") : "data-table static";
  const tableClass = config.tableClass ? `${tableBase} ${config.tableClass}` : tableBase;
  const table = h("table", { class: tableClass, ...(config.tableId ? { id: config.tableId } : {}), "aria-label": `${config.label} list` }, colgroup, h("thead", null, head), tbody);
  const pager = isCursor ? null : h("nav", { class: "data-pager", "aria-label": `${config.label} pages` });
  const moreBox = isCursor ? h("div", { class: "kmore" }) : null;
  const beforeNodes = config.beforeTable ? (Array.isArray(config.beforeTable) ? config.beforeTable : [config.beforeTable]) : [];
  const el = h("section", { class: config.listClass ? `data-list ${config.listClass}` : "data-list" }, bar, ...beforeNodes, h("div", { class: "data-table-wrap" }, table), pager, moreBox);
  let draggingKey = null;

  function paintHead() {
    head.replaceChildren(...columns.map((c) => {
      const cls = ((c.narrow === false ? "narrow-hide " : "") + (c.icon ? "icon-col " : "") + (c.headCls || "")).trim() || null;
      const hiddenLabel = Boolean(c.icon || c.srTitle);
      if (!c.sort) return h("th", { class: cls, scope: "col" }, hiddenLabel ? h("span", { class: "sr-only" }, c.title) : c.title);
      const on = state.sort === c.sort;
      return h("th", { class: cls, scope: "col", "aria-sort": on ? (state.order === "asc" ? "ascending" : "descending") : "none" },
        h("button", { type: "button", class: "sort-btn" + (on ? " on" : ""), onclick: () => { Object.assign(state, nextSort(state, c.sort, c.firstOrder || "asc", columnless), { page: 1 }); paintHead(); load(); } },
          c.title, h("span", { class: "sort-ind", "aria-hidden": "true" }, on ? (state.order === "asc" ? "▲" : "▼") : "▲")));
    }));
  }

  const filtering = () => !!(state.q || "").trim() || (config.filters || []).some((filter) => !isInitial(filter, state.filters[filter.key]));
  const isRowEditing = (tr) => tr.classList.contains("is-renaming") || Boolean(tr.querySelector(TRANSIENT_UI_SELECTOR));

  function rowFor(row) {
    const rowKey = keyOf(row);
    const interactive = Boolean(config.onPick);
    const extraAttrs = config.rowAttrs ? config.rowAttrs(row) : {};
    const tr = h("tr", {
      "data-key": rowKey,
      ...extraAttrs,
      ...(interactive ? {
        tabindex: "0",
        ...(!hasColumnPicks ? { onclick: () => { if (!isRowEditing(tr)) config.onPick(row); } } : {}),
        onkeydown: (e) => {
          if (isRowEditing(tr)) return;
          if (e.target === tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); config.onPick(row); }
        },
      } : {}),
    });
    for (const c of columns) {
      const cell = c.cell(row, tr);
      const canPick = interactive && (!hasColumnPicks || c.pick);
      const cls = ((c.narrow === false ? "narrow-hide " : "") + (c.icon ? "icon-col " : "") + (hasColumnPicks && c.pick ? "pick-cell " : "") + (c.cls || "")).trim() || null;
      const td = h("td", { class: cls, ...(hasColumnPicks && canPick ? { onclick: () => { if (!isRowEditing(tr)) config.onPick(row); } } : {}) }, cell);
      if (c.stop) td.addEventListener("click", (e) => e.stopPropagation());
      tr.append(td);
    }
    if (config.onReorder) {
      let fromHandle = false;
      tr.addEventListener("pointerdown", (e) => {
        fromHandle = Boolean(e.target instanceof Element && e.target.closest(".drag-handle"));
        tr.draggable = fromHandle;
      });
      tr.addEventListener("pointerup", () => {
        fromHandle = false;
        tr.draggable = false;
      });
      tr.addEventListener("dragstart", (e) => {
        if (!fromHandle) {
          e.preventDefault();
          return;
        }
        draggingKey = rowKey;
        tr.classList.add("dragging");
        e.dataTransfer?.setData("text/plain", rowKey);
      });
      tr.addEventListener("dragend", () => {
        fromHandle = false;
        tr.draggable = false;
        draggingKey = null;
        tr.classList.remove("dragging");
        tbody.querySelectorAll("tr.drag-over").forEach((n) => n.classList.remove("drag-over"));
      });
      tr.addEventListener("dragover", (e) => {
        if (draggingKey === null || draggingKey === rowKey) return;
        e.preventDefault();
        tr.classList.add("drag-over");
      });
      tr.addEventListener("dragleave", () => tr.classList.remove("drag-over"));
      tr.addEventListener("drop", (e) => {
        e.preventDefault();
        tr.classList.remove("drag-over");
        const from = draggingKey;
        draggingKey = null;
        if (from !== null && from !== rowKey) config.onReorder(from, rowKey, result.items);
      });
    }
    return tr;
  }

  const resolveText = (value, fallback) => (typeof value === "function" ? value(state) : (value || fallback));

  function paintRowsNow() {
    const rows = result.items.map(rowFor);
    const emptyText = filtering()
      ? resolveText(config.emptyFound, "Nothing matches.")
      : resolveText(config.empty, "Nothing here yet.");
    tbody.replaceChildren(...(rows.length ? rows
      : [h("tr", { class: "empty-row", ...(config.emptyRowId ? { id: config.emptyRowId } : {}) }, h("td", { colspan: String(columns.length), class: "empty" }, emptyText))]));
    paintSelection();
  }
  const rowRenderer = createDeferredRenderer(() => tbody, paintRowsNow);
  const paintRows = () => rowRenderer.run();

  function paintSelection() {
    const byKey = new Map(result.items.map((r) => [keyOf(r), r]));
    for (const tr of tbody.querySelectorAll("tr[data-key]")) {
      const row = byKey.get(tr.getAttribute("data-key"));
      const on = !!row && !!config.isSelected && config.isSelected(row);
      tr.classList.toggle("selected", on);
      tr.setAttribute("aria-selected", String(on));
    }
  }

  function paintPager() {
    if (isCursor && moreBox) {
      moreBox.replaceChildren(
        ...(hasMore ? [h("button", { type: "button", class: "btn", onclick: () => load({ append: true }) }, "Show more")] : []),
      );
      return;
    }
    if (!pager) return;
    const pages = totalPagesOf(result.total, state.pageSize);
    pager.hidden = pagination === "none" || pagerHidden(result.total, state.pageSize, state.page);
    if (pager.hidden) { pager.replaceChildren(); return; }
    const [start, end] = rangeOf(state.page, state.pageSize, result.total);
    const go = (page) => { state.page = page; load(); };
    const step = (text, label, page, disabled) => h("button", { type: "button", class: "btn small", "aria-label": label, disabled, onclick: () => go(page) }, text);
    pager.replaceChildren(
      h("div", { class: "data-pager-info" }, h("span", { class: "range" }, `${start}–${end} of ${result.total}`),
        h("select", { "aria-label": "Rows per page", onchange: (e) => { state.pageSize = Number(e.target.value); state.page = 1; load(); } },
          PAGE_SIZES.map((n) => h("option", { value: String(n), selected: n === state.pageSize }, String(n))))),
      h("div", { class: "data-pager-pages" },
        step("|<", "First page", 1, state.page <= 1), step("‹", "Previous page", state.page - 1, state.page <= 1),
        ...pageNumbers(state.page, pages).map((n) => n === "…" ? h("span", { class: "gap", "aria-hidden": "true" }, "…")
          : h("button", { type: "button", class: "btn small" + (n === state.page ? " on" : ""), "aria-current": n === state.page ? "page" : null, "aria-label": `Page ${n}`, onclick: () => go(n) }, String(n))),
        step("›", "Next page", state.page + 1, state.page >= pages), step(">|", "Last page", pages, state.page >= pages)));
  }

  // Asks for the page the state describes. A newer request replaces an older one that is still on its way.
  async function load(options = {}) {
    const { append = false, keep = false } = options || {};
    if (isCursor && append && inFlight) return null;
    if (controller) controller.abort();
    const mine = controller = new AbortController();
    inFlight = true;
    tbody.setAttribute("aria-busy", "true");
    const extra = { ...(config.fixed ? config.fixed() : {}) };
    for (const filter of config.filters || []) Object.assign(extra, filterParams(filter, state.filters[filter.key]));
    try {
      if (isCursor) {
        const size = keep ? Math.min(200, Math.max(defaultPageSize, result.items.length)) : defaultPageSize;
        let pageData;
        if (config.fetchPage) {
          [pageData] = await Promise.all([
            config.fetchPage({ state, append, cursor: append ? nextCursor : null, page: append ? nextPage : 1, size, signal: mine.signal }),
            config.prepare ? config.prepare() : null,
          ]);
        } else {
          const url = `${config.path()}?${cursorQueryOf(state, { limit: size, cursor: append ? nextCursor : null, extra })}`;
          const [raw] = await Promise.all([
            api("GET", url, undefined, { signal: mine.signal }),
            config.prepare ? config.prepare() : null,
          ]);
          pageData = {
            items: raw.items || [],
            hasMore: Boolean(raw.page_info?.has_more),
            nextCursor: raw.page_info?.next_cursor || null,
          };
        }
        if (mine !== controller || !pageData) return null;
        const pageItems = pageData.items || [];
        const nextItems = append ? result.items.concat(pageItems) : pageItems;
        hasMore = Boolean(pageData.hasMore);
        nextCursor = pageData.nextCursor ?? null;
        nextPage = pageData.nextPage ?? (append ? nextPage + 1 : 2);
        result = { items: nextItems, total: nextItems.length, page: 1, page_size: size, total_pages: 1 };
        loaded = true;
        pageItems.forEach((row) => known.set(keyOf(row), row));
        paintRows();
        paintPager();
        const payload = { items: nextItems, hasMore, nextCursor, append };
        if (config.onLoaded) config.onLoaded(payload);
        return payload;
      }

      const [raw] = await Promise.all([
        api("GET", pagination === "none" ? config.path() : `${config.path()}?${queryOf(state, extra)}`, undefined, { signal: mine.signal }),
        config.prepare ? config.prepare() : null,
      ]);
      if (mine !== controller) return null;
      let answer = raw;
      if (pagination === "none") {
        const list = Array.isArray(answer) ? answer : (answer.items || []);
        answer = { items: list, total: list.length, page: 1, page_size: Math.max(list.length, 1), total_pages: 1 };
      }
      const retry = pageToRetry(state.page, answer.total_pages);
      if (retry !== null) { state.page = retry; return load(); }  // the last row of the last page was removed
      result = answer;
      loaded = true;
      answer.items.forEach((row) => known.set(keyOf(row), row));
      paintHead();
      paintRows();
      paintPager();
      if (config.onLoaded) config.onLoaded({ ...answer, items: answer.items });
      return answer;
    } catch (error) {
      if (isAbort(error)) return null;
      if (config.onError) { config.onError(error); return null; }
      throw error;
    } finally {
      if (mine === controller) {
        inFlight = false;
        tbody.removeAttribute("aria-busy");
      }
    }
  }
  paintHead();

  return {
    el, state, load,
    get items() { return result.items; },
    get total() { return result.total; },
    get loaded() { return loaded; },
    // A row seen at any time (the one in the right panel may not be on this page now).
    find: (key) => known.get(String(key)),
    paintSelection,
    flushPaint: () => rowRenderer.flush(),
    clearPendingPaint: () => rowRenderer.clear(),
    forget: (key) => known.delete(String(key)),
  };
}
