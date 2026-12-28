import { h } from "./dom.js";

/** @type {ReturnType<typeof setTimeout> | null} */
export let toastTimer = null;

// The popup area of a screen (notices.js) takes the messages of the actions; `toastSink` is it. A page without one (the
// sign-in page) shows the message as a plain toast.
/** @type {((message: string, bad: boolean, ms: number) => boolean) | null} */
let toastSink = null;

/** @param {((message: string, bad: boolean, ms: number) => boolean) | null} fn */
export function setToastSink(fn) { toastSink = fn; }

/**
 * @param {string} message
 * @param {boolean} [bad]
 * @param {number} [ms]
 */
export function toast(message, bad = false, ms = bad ? 7000 : 3000) {
  if (toastSink && toastSink(message, bad, ms)) return;
  document.querySelector(".toast")?.remove();
  const el = h("div", { class: "toast" + (bad ? " bad" : ""), role: bad ? "alert" : "status" }, message);
  document.body.append(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), ms);
}
