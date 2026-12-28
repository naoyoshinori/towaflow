// Unit tests for pure async concurrency primitives in core/async.js.

import test from "node:test";
import assert from "node:assert/strict";

import { createLatestGuard, createSingleFlight } from "../../src/towaflow/web/js/core/async.js";

test("createLatestGuard tracks monotonic tokens and invalidation", () => {
  const guard = createLatestGuard();
  const t1 = guard.next();
  assert.equal(guard.isCurrent(t1), true);

  const t2 = guard.next();
  assert.ok(t2 > t1);
  assert.equal(guard.isCurrent(t1), false);
  assert.equal(guard.isCurrent(t2), true);

  guard.invalidate();
  assert.equal(guard.isCurrent(t2), false);

  const t3 = guard.next();
  assert.ok(t3 > t2);
  assert.equal(guard.isCurrent(t3), true);

  // Independent guards do not interfere with each other.
  const other = createLatestGuard();
  const o1 = other.next();
  assert.equal(guard.isCurrent(t3), true);
  assert.equal(other.isCurrent(o1), true);
});

test("createSingleFlight drops re-entrant calls and notifies onChange", async () => {
  /** @type {boolean[]} */
  const transitions = [];
  const lock = createSingleFlight((busy) => transitions.push(busy));
  assert.equal(lock.busy, false);

  /** @type {(value: string) => void} */
  let resolveFirst = () => {};
  let runs = 0;

  const firstPromise = lock.run(
    () =>
      new Promise((resolve) => {
        runs += 1;
        resolveFirst = resolve;
      }),
  );

  assert.equal(lock.busy, true);
  assert.deepEqual(transitions, [true]);

  const skipped = await lock.run(async () => {
    runs += 1;
    return "second";
  });
  assert.equal(skipped, undefined);
  assert.equal(runs, 1);

  resolveFirst("first");
  assert.equal(await firstPromise, "first");
  assert.equal(lock.busy, false);
  assert.deepEqual(transitions, [true, false]);

  const third = await lock.run(async () => {
    runs += 1;
    return "third";
  });
  assert.equal(third, "third");
  assert.equal(runs, 2);
  assert.deepEqual(transitions, [true, false, true, false]);
});

test("createSingleFlight releases busy state when the task rejects", async () => {
  /** @type {boolean[]} */
  const transitions = [];
  const lock = createSingleFlight((busy) => transitions.push(busy));

  await assert.rejects(
    () =>
      lock.run(async () => {
        assert.equal(lock.busy, true);
        throw new Error("boom");
      }),
    /boom/,
  );

  assert.equal(lock.busy, false);
  assert.deepEqual(transitions, [true, false]);

  // Subsequent runs succeed after a failed run.
  const recovered = await lock.run(async () => "ok");
  assert.equal(recovered, "ok");
  assert.equal(lock.busy, false);
});
