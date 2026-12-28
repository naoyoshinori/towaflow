import { isMenuOpenIn, onPopupClose } from "./menu.js";
import {
  TRANSIENT_UI_SELECTOR,
  createDeferredRenderer as createDeferredRendererWith,
  isContainerBusy as isContainerBusyWith,
} from "./redraw-guard-logic.js";

export { TRANSIENT_UI_SELECTOR };

/**
 * @param {Element | null | undefined} container
 * @returns {boolean}
 */
export const isContainerBusy = (container) => isContainerBusyWith(container, { isMenuOpenIn });

/**
 * @param {() => Element | null | undefined} getContainer
 * @param {() => void} paint
 */
export const createDeferredRenderer = (getContainer, paint) =>
  createDeferredRendererWith(getContainer, paint, { isMenuOpenIn, onPopupClose });
