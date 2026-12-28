import test from "node:test";
import assert from "node:assert/strict";

import { createDeferredRenderer, isContainerBusy } from "../../src/towaflow/web/js/ui/redraw-guard-logic.js";

function makeFakeContainer({ connected = true, transient = false } = {}) {
  return {
    isConnected: connected,
    transient,
    querySelector(selector) {
      return this.transient && selector.includes("data-transient-ui") ? {} : null;
    },
  };
}

test("createDeferredRenderer paints immediately when container is idle", () => {
  const container = makeFakeContainer();
  let paints = 0;
  const renderer = createDeferredRenderer(() => /** @type {any} */ (container), () => { paints += 1; }, {
    isMenuOpenIn: () => false,
    onPopupClose: () => {},
  });

  renderer.run();
  assert.equal(paints, 1);
  assert.equal(renderer.isPending(), false);
});

test("createDeferredRenderer defers while popup menu is open and flushes on close", async () => {
  const container = makeFakeContainer();
  let menuOpen = true;
  /** @type {Array<() => void>} */
  const closeCallbacks = [];
  let paints = 0;

  const renderer = createDeferredRenderer(() => /** @type {any} */ (container), () => { paints += 1; }, {
    isMenuOpenIn: () => menuOpen,
    onPopupClose: (fn) => { closeCallbacks.push(fn); },
  });

  renderer.run();
  renderer.run();
  assert.equal(paints, 0);
  assert.equal(renderer.isPending(), true);
  assert.equal(closeCallbacks.length, 1);

  menuOpen = false;
  closeCallbacks.splice(0).forEach((fn) => fn());
  await Promise.resolve();

  assert.equal(paints, 1);
  assert.equal(renderer.isPending(), false);
});

test("createDeferredRenderer stays deferred when menu closes into transient inline UI", async () => {
  const container = makeFakeContainer();
  let menuOpen = true;
  /** @type {Array<() => void>} */
  const closeCallbacks = [];
  let paints = 0;

  const renderer = createDeferredRenderer(() => /** @type {any} */ (container), () => { paints += 1; }, {
    isMenuOpenIn: () => menuOpen,
    onPopupClose: (fn) => { closeCallbacks.push(fn); },
  });

  renderer.run();
  assert.equal(paints, 0);
  assert.equal(renderer.isPending(), true);

  // Menu closes and synchronously starts inline rename before onClose runs.
  menuOpen = false;
  container.transient = true;
  closeCallbacks.splice(0).forEach((fn) => fn());
  await Promise.resolve();

  assert.equal(paints, 0);
  assert.equal(renderer.isPending(), true);

  // Inline rename finishes and caller invokes flush().
  container.transient = false;
  renderer.flush();

  assert.equal(paints, 1);
  assert.equal(renderer.isPending(), false);
});

test("createDeferredRenderer drops pending paint when cleared or disconnected", () => {
  const container = makeFakeContainer({ transient: true });
  let paints = 0;
  const renderer = createDeferredRenderer(() => /** @type {any} */ (container), () => { paints += 1; }, {
    isMenuOpenIn: () => false,
    onPopupClose: () => {},
  });

  assert.equal(isContainerBusy(/** @type {any} */ (container), { isMenuOpenIn: () => false }), true);
  renderer.run();
  assert.equal(renderer.isPending(), true);

  renderer.clear();
  container.transient = false;
  renderer.flush();
  assert.equal(paints, 0);

  container.transient = true;
  renderer.run();
  container.transient = false;
  container.isConnected = false;
  renderer.flush();
  assert.equal(paints, 0);
  assert.equal(renderer.isPending(), false);
});
