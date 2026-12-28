// The pure parts of the data list (list-view.js): paging arithmetic, the page-number strip, the sort toggle and the
// query string. No DOM here, so Node can run them (tests/js/list-logic.test.mjs).

export const PAGE_SIZES = [25, 50, 100];

// "1–25 of 142"; the range of the rows on `page`.
export function rangeOf(page, pageSize, total) {
  if (total === 0) return [0, 0];
  const start = (page - 1) * pageSize + 1;
  return [start, Math.min(total, page * pageSize)];
}

export const totalPagesOf = (total, pageSize) => (total === 0 ? 0 : Math.ceil(total / pageSize));

// The pager is out of the way while everything fits on the smallest page size, so a larger size can always be undone.
export const pagerHidden = (total, _pageSize, page) => total <= PAGE_SIZES[0] && page === 1;

// After a delete or a refresh the page asked for may be past the end: the last page then (null: the page is fine).
export const pageToRetry = (page, totalPages) => (totalPages > 0 && page > totalPages ? totalPages : null);

// The page buttons: at most seven entries, the first and the last page always there, "…" for what is left out.
export function pageNumbers(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
  if (page <= 4) return [1, 2, 3, 4, 5, "…", totalPages];
  if (page >= totalPages - 3) return [1, "…", totalPages - 4, totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
  return [1, "…", page - 1, page, page + 1, "…", totalPages];
}

// Choosing the column that is sorted already turns the order round; another column starts in its own first order.
// With `reset` (the list's own default order, which no column stands for) a third choice goes back to it.
export function nextSort(current, key, firstOrder = "asc", reset = null) {
  if (reset && current.sort === key && current.order !== firstOrder) return { sort: reset.sort, order: reset.order };
  if (current.sort === key) return { sort: key, order: current.order === "asc" ? "desc" : "asc" };
  return { sort: key, order: firstOrder };
}

// ---- Filter chips ---------------------------------------------------------------------------------------------------
// A filter is one of three kinds. "archive": the chips Active and Archived, at least one on (both: all). "multi": the
// chips of a status or a type; none on is no filter, several on match any of them. "period": exclusive presets of the
// time (All, 24h, 7d, 30d) and a custom range.

export const ARCHIVE_OPTIONS = [["active", "Active"], ["archived", "Archived"]];
export const PERIOD_PRESETS = [["all", "All"], ["24h", "24h"], ["7d", "7d"], ["30d", "30d"]];
const PERIOD_HOURS = { "24h": 24, "7d": 24 * 7, "30d": 24 * 30 };

export function initialFilter(filter) {
  if (filter.kind === "archive") return ["active"];
  if (filter.kind === "period") return { preset: "all", from: "", to: "" };
  return [];
}

// The archive parameter of the chips that are on.
export function archiveOf(selected) {
  const on = new Set(selected);
  return on.has("active") && on.has("archived") ? "all" : on.has("archived") ? "archived" : "active";
}

// Turns one chip over. The archive chips keep one on: the last one on cannot be turned off.
export function toggleChip(filter, selected, value) {
  const on = selected.includes(value);
  if (filter.kind === "archive" && on && selected.length === 1) return selected;
  return on ? selected.filter((v) => v !== value) : [...selected, value];
}

// A date or a date and time typed in the browser, as a time with the browser's zone (the API needs the zone): a date
// alone is the start of that day, or its last second when `end` is set.
export function toZoned(text, end = false) {
  if (!text) return "";
  const moment = new Date(text.includes("T") ? text : `${text}T${end ? "23:59:59" : "00:00:00"}`);
  if (Number.isNaN(moment.getTime())) return "";
  return moment.toISOString().replace(/\.\d{3}Z$/, "Z");
}

// The query parameters of a period; `now` is a Date (a parameter, so that the result can be tested).
export function periodParams(value, now = new Date()) {
  if (value.preset === "custom") {
    const params = {};
    const from = toZoned(value.from), to = toZoned(value.to, true);
    if (from) params.from = from;
    if (to) params.to = to;
    return params;
  }
  const hours = PERIOD_HOURS[value.preset];
  if (!hours) return {};
  return { from: new Date(now.getTime() - hours * 3600 * 1000).toISOString().replace(/\.\d{3}Z$/, "Z") };
}

// The query parameters one filter contributes.
export function filterParams(filter, value, now = new Date()) {
  if (filter.kind === "archive") return { archive: archiveOf(value) };
  if (filter.kind === "period") return periodParams(value, now);
  return { [filter.param]: value };
}

// Whether a filter is as it is at first (the Reset link shows when one is not).
export function isInitial(filter, value) {
  if (filter.kind === "period") return value.preset === "all";
  const first = initialFilter(filter);
  return Array.isArray(first) && value.length === first.length && first.every((v) => value.includes(v));
}

// The query of the list: the paging, the sort, the search text (when there is some) and the filters' own parameters. A
// parameter with a list of values is repeated (?status=todo&status=done).
export function queryOf(state, extra = {}) {
  const query = new URLSearchParams({ page: String(state.page), page_size: String(state.pageSize), sort: state.sort, order: state.order });
  const q = (state.q || "").trim();
  if (q) query.set("q", q);
  for (const [key, value] of Object.entries(extra)) {
    if (Array.isArray(value)) for (const item of value) query.append(key, String(item));
    else if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
  }
  return query.toString();
}

// The query of a cursor-paginated list: limit, optional cursor, search text, and fixed/filter parameters.
export function cursorQueryOf(state, { limit, cursor = null, extra = {} }) {
  const query = new URLSearchParams({ limit: String(limit) });
  const q = (state.q || "").trim();
  if (q) query.set("q", q);
  if (cursor) query.set("cursor", cursor);
  for (const [key, value] of Object.entries(extra)) {
    if (Array.isArray(value)) for (const item of value) query.append(key, String(item));
    else if (value !== undefined && value !== null && value !== "") query.set(key, String(value));
  }
  return query.toString();
}
