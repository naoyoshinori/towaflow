// Pure data-list logic unit tests executed natively via node --test.

import test from "node:test";
import assert from "node:assert/strict";

import * as m from "../../src/towaflow/web/js/ui/list-logic.js";

test("the range and the pager visibility", () => {
  assert.deepEqual(m.rangeOf(1, 25, 142), [1, 25]);
  assert.deepEqual(m.rangeOf(6, 25, 142), [126, 142]);
  assert.deepEqual(m.rangeOf(1, 25, 0), [0, 0]);
  assert.equal(m.pagerHidden(25, 25, 1), true);
  assert.equal(m.pagerHidden(26, 25, 1), false);
  assert.equal(m.pagerHidden(26, 50, 1), false); // a larger size can be undone
  assert.equal(m.pagerHidden(10, 100, 1), true);
  assert.equal(m.pagerHidden(5, 25, 2), false); // on a later page it stays, to go back
});

test("a page past the end falls back to the last page", () => {
  assert.equal(m.pageToRetry(3, 2), 2);
  assert.equal(m.pageToRetry(2, 2), null);
  assert.equal(m.pageToRetry(1, 0), null);
});

test("the page number strip has at most seven entries", () => {
  assert.deepEqual(m.pageNumbers(1, 3), [1, 2, 3]);
  assert.deepEqual(m.pageNumbers(2, 10), [1, 2, 3, 4, 5, "…", 10]);
  assert.deepEqual(m.pageNumbers(5, 10), [1, "…", 4, 5, 6, "…", 10]);
  assert.deepEqual(m.pageNumbers(9, 10), [1, "…", 6, 7, 8, 9, 10]);
});

test("the sort toggles and the query leaves out what is empty", () => {
  assert.deepEqual(m.nextSort({ sort: "title", order: "asc" }, "title"), { sort: "title", order: "desc" });
  assert.deepEqual(m.nextSort({ sort: "title", order: "asc" }, "number", "desc"), { sort: "number", order: "desc" });
  assert.deepEqual(
    m.nextSort({ sort: "number", order: "asc" }, "number", "desc", { sort: "default", order: "desc" }),
    { sort: "default", order: "desc" },
  ); // the second click's opposite order is followed by the way back
  const query = m.queryOf(
    { page: 2, pageSize: 50, sort: "title", order: "asc", q: "  " },
    { status: "", archive: "all" },
  );
  assert.equal(query, "page=2&page_size=50&sort=title&order=asc&archive=all");
});

test("the archive chips keep one on and name the archive parameter", () => {
  const archive = { kind: "archive" };
  assert.equal(m.archiveOf(["active"]), "active");
  assert.equal(m.archiveOf(["archived"]), "archived");
  assert.equal(m.archiveOf(["active", "archived"]), "all");
  assert.deepEqual(m.toggleChip(archive, ["active"], "active"), ["active"]); // the last one stays on
  assert.deepEqual(m.toggleChip(archive, ["active"], "archived"), ["active", "archived"]);
  assert.deepEqual(m.toggleChip(archive, ["active", "archived"], "active"), ["archived"]);
});

test("the status chips may all be off and are sent as repeated parameters", () => {
  const multi = { kind: "multi", param: "status" };
  assert.deepEqual(m.toggleChip(multi, ["todo"], "todo"), []);
  assert.deepEqual(m.toggleChip(multi, ["todo"], "done"), ["todo", "done"]);
  assert.deepEqual(m.filterParams(multi, ["todo", "done"]), { status: ["todo", "done"] });
  const state = { page: 1, pageSize: 25, sort: "number", order: "asc", q: "" };
  assert.equal(
    m.queryOf(state, { status: ["todo", "done"], scope: "finished", empty: [], none: "" }),
    "page=1&page_size=25&sort=number&order=asc&status=todo&status=done&scope=finished",
  );
});

test("a period is a time before now or a custom range with the zone", () => {
  const now = new Date("2026-11-20T12:00:00Z");
  assert.deepEqual(m.periodParams({ preset: "all" }, now), {});
  assert.deepEqual(m.periodParams({ preset: "24h" }, now), { from: "2026-11-19T12:00:00Z" });
  assert.deepEqual(m.periodParams({ preset: "7d" }, now), { from: "2026-11-13T12:00:00Z" });
  assert.deepEqual(m.periodParams({ preset: "30d" }, now), { from: "2026-10-21T12:00:00Z" });
  const custom = m.periodParams({ preset: "custom", from: "2026-11-01", to: "2026-11-02" });
  assert.match(custom.from, /^2026-1[01]-\d\dT\d\d:\d\d:00Z$/); // the start of the day in the local zone
  assert.match(custom.to, /^2026-11-0[12]T\d\d:\d\d:59Z$/); // its last second
  assert.deepEqual(m.periodParams({ preset: "custom", from: "", to: "" }), {});
  assert.equal(m.toZoned("2026-11-20T10:30").slice(-1), "Z");
});

test("a filter is initial until a chip is changed", () => {
  assert.equal(m.isInitial({ kind: "archive" }, ["active"]), true);
  assert.equal(m.isInitial({ kind: "archive" }, ["archived"]), false);
  assert.equal(m.isInitial({ kind: "multi" }, []), true);
  assert.equal(m.isInitial({ kind: "multi" }, ["todo"]), false);
  assert.equal(m.isInitial({ kind: "period" }, { preset: "all" }), true);
  assert.equal(m.isInitial({ kind: "period" }, { preset: "7d" }), false);
});

test("cursorQueryOf includes limit, optional cursor, trimmed q, and repeated extras", () => {
  assert.equal(
    m.cursorQueryOf({ q: "  hello  " }, { limit: 25, cursor: "abc", extra: { archive: "active", type: ["task", "note"], empty: "" } }),
    "limit=25&q=hello&cursor=abc&archive=active&type=task&type=note",
  );
  assert.equal(
    m.cursorQueryOf({ q: "" }, { limit: 50, extra: { archive: "archived" } }),
    "limit=50&archive=archived",
  );
});
