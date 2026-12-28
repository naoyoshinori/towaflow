// Pure deferred-redraw guard (no browser globals so Node tests can run it directly).
// Wraps replaceChildren()-style paint functions so background refreshes do not detach
// open popup menus or active transient inline UI (such as inline rename inputs).

export const TRANSIENT_UI_SELECTOR = "[data-transient-ui], .inline-rename-input";

/**
 * Return true when `container` currently hosts an open popup menu anchor or active transient inline UI.
 *
 * @param {Element | null | undefined} container
 * @param {{ isMenuOpenIn: (node: Node | null) => boolean }} hooks
 * @returns {boolean}
 */
export function isContainerBusy(container, hooks) {
  if (!container) return false;
  return hooks.isMenuOpenIn(container) || Boolean(container.querySelector(TRANSIENT_UI_SELECTOR));
}

/**
 * Wrap a DOM paint function so calls are deferred while `getContainer()` hosts an open popup menu or
 * transient inline UI. Deferred paints flush automatically when the popup closes, or when the caller
 * invokes `flush()` after inline editing ends.
 *
 * @param {() => Element | null | undefined} getContainer
 * @param {() => void} paint
 * @param {{
 *   isMenuOpenIn: (node: Node | null) => boolean,
 *   onPopupClose: (fn: () => void) => void,
 * }} hooks
 * @returns {{ run: () => void, flush: () => void, isPending: () => boolean, clear: () => void }}
 */
export function createDeferredRenderer(getContainer, paint, hooks) {
  let pending = false;
  let waitingPopup = false;

  function watchPopup(container) {
    if (waitingPopup || !hooks.isMenuOpenIn(container)) return;
    waitingPopup = true;
    hooks.onPopupClose(() => {
      waitingPopup = false;
      queueMicrotask(flush);
    });
  }

  function flush() {
    if (!pending) return;
    const container = getContainer();
    if (!container || !container.isConnected) {
      pending = false;
      return;
    }
    if (isContainerBusy(container, hooks)) {
      watchPopup(container);
      return;
    }
    pending = false;
    paint();
  }

  function run() {
    const container = getContainer();
    if (container && isContainerBusy(container, hooks)) {
      pending = true;
      watchPopup(container);
      return;
    }
    pending = false;
    paint();
  }

  return {
    run,
    flush,
    isPending: () => pending,
    clear: () => { pending = false; },
  };
}
