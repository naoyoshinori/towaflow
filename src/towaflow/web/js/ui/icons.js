import { h } from "./dom.js";
import { toast } from "./toast.js";

export const SVG_NS = "http://www.w3.org/2000/svg";

export const ICONS = {  // inline line icons: no files, nothing loaded from other sites
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h8"/>',
  check: '<path d="M5 13l4 4L19 7"/>',
  undo: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
  redo: '<path d="M15 14l5-5-5-5"/><path d="M20 9H9.5a5.5 5.5 0 0 0 0 11H13"/>',
  enter: '<path d="M20 5v7a3 3 0 0 1-3 3H5M9 11l-4 4 4 4"/>',
  send: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  stop: '<rect x="4" y="4" width="16" height="16" rx="2.5" fill="currentColor" stroke="none"/>',
  sparkles: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16v4M17 18h4"/>',
  star: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  "plus-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/>',
  trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="M5.64 5.64l12.72 12.72"/>',
  grip: '<circle cx="9" cy="6" r="1.2"/><circle cx="15" cy="6" r="1.2"/><circle cx="9" cy="12" r="1.2"/><circle cx="15" cy="12" r="1.2"/><circle cx="9" cy="18" r="1.2"/><circle cx="15" cy="18" r="1.2"/>',
  pin: '<path d="M9 4h6l-1 5 3 3v2H7v-2l3-3z"/><path d="M12 14v6"/>',
  pause: '<path d="M9 5v14M15 5v14"/>',
  expand: '<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/>',
  collapse: '<path d="M20 10h-6V4M4 14h6v6M14 10l7-7M10 14l-7 7"/>',
  chat: '<path d="M14 9a2 2 0 0 1-2 2H6l-4 4V4c0-1.1.9-2 2-2h8a2 2 0 0 1 2 2z"/><path d="M18 9h2a2 2 0 0 1 2 2v11l-4-4h-6a2 2 0 0 1-2-2v-1"/>',
  "new-chat": '<path d="M13 3H5a2 2 0 0 0-2 2v16l4-4h12a2 2 0 0 0 2-2v-4"/><path d="M19 2v6"/><path d="M16 5h6"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  chevron: '<path d="M6 9l6 6 6-6"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  play: '<polygon points="5,3 19,12 5,21"/>',
  tasks: '<path d="M21 10.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h12.5"/><path d="m9 11 3 3L22 4"/>',
  queue: '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
  history: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
  sliders: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  shield: '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3M14 9l2 2"/>',
  settings: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
  workspace: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  logout: '<path d="M10 17l5-5-5-5"/><path d="M15 12H3"/><path d="M12 3h6a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-6"/>',
  save: '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v6h8V3M8 21v-7h8v7"/>',
  more: '<circle cx="5" cy="12" r="1.8" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.8" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.8" fill="currentColor" stroke="none"/>',
  bell: '<path d="M6 9a6 6 0 0 1 12 0c0 6 2 7 2 7H4s2-1 2-7"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  file: '<path d="M6 3h9l4 4v14H6z"/><path d="M15 3v4h4M9 12h6M9 16h6"/>',
  knowledge: '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
  note: '<path d="M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z"/>',
  archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11h14V8M10 12h4"/>',
  palette: '<circle cx="13.5" cy="6.5" r=".5" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".5" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".5" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".5" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/>',
  workspaces: '<rect width="7" height="7" x="3" y="3" rx="1.5"/><rect width="7" height="7" x="14" y="3" rx="1.5"/><rect width="7" height="7" x="14" y="14" rx="1.5"/><rect width="7" height="7" x="3" y="14" rx="1.5"/>',
  container: '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
  workflow: '<circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M6 9v6"/><path d="M18 9v1a2 2 0 0 1-2 2H8a2 2 0 0 0-2 2"/>',
};

/**
 * @param {keyof typeof ICONS} name
 * @returns {SVGSVGElement}
 */
export function icon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");  // style.css sizes it (--icon-size); the 20 below is the size before the style sheet is there
  svg.setAttribute("width", "20");
  svg.setAttribute("height", "20");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML = ICONS[name];  // a constant from this file, never server text
  return svg;
}

/**
 * @param {keyof typeof ICONS} name
 * @param {string} text
 * @param {(event: MouseEvent) => any} onclick
 * @param {{ class?: string, disabled?: boolean }} [extra]
 * @returns {HTMLButtonElement}
 */
export function iconButton(name, text, onclick, extra = {}) {
  return h("button", { type: "button", class: "iconbtn " + (extra.class || ""), title: text, "aria-label": text, onclick, ...(extra.disabled ? { disabled: true } : {}) }, icon(name));
}

export function copyIconButton(text, getValue, extra = {}) {
  let timer = 0;
  const button = iconButton("copy", text, async () => {
    try {
      await navigator.clipboard.writeText(getValue() ?? "");
      clearTimeout(timer);
      button.replaceChildren(icon("check"));
      button.classList.add("is-copied");
      button.dataset.copied = "true";
      timer = window.setTimeout(() => {
        button.replaceChildren(icon("copy"));
        button.classList.remove("is-copied");
        delete button.dataset.copied;
      }, 1500);
    } catch (_) {
      toast("Copy is not available here", true);
    }
  }, extra);
  return button;
}

export function brandLogo() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "112 16 385 72");
  svg.setAttribute("height", "28");
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML =
    '<g transform="skewX(-12.4)">' +
    '<path fill="#FFFFFF" d="M122.65 33.21H141.48V82H154.53V33.21H173.32V22H122.65Z M190.93 82.65C204.13 82.65 212.57 73.93 212.57 60.52C212.57 47.07 204.13 38.3 190.93 38.3C177.76 38.3 169.28 47.07 169.28 60.52C169.28 73.97 177.76 82.65 190.93 82.65ZM190.93 72.95C185.55 72.95 181.96 68.26 181.92 60.52C181.92 52.69 185.51 47.96 190.93 47.96C196.27 47.96 199.93 52.73 199.93 60.52C199.93 68.26 196.27 72.95 190.93 72.95Z M226.06 82H239.11L246.93 55.59H247.1L254.84 82H267.92L280.03 38.96H267.43L260.46 67.2H260.3L253.17 38.96H240.82L233.6 67.29H233.44L226.55 38.96H213.96Z M296.01 82.65C302.41 82.65 306.61 80.25 308.97 75.93H309.13V82H320.99V52.49C320.99 44.3 313.78 38.3 302.04 38.3C289.89 38.3 283.13 44.7 282.64 52.73H294.5C294.83 49.43 297.72 47.39 301.88 47.39C305.99 47.39 308.6 49.35 308.6 52.45V52.65C308.6 55.38 305.83 55.79 298.01 56.52C288.96 57.3 281.21 60.19 281.21 69.89C281.21 78.49 287.41 82.65 296.01 82.65ZM299.6 74.13C295.72 74.13 293.2 72.42 293.2 69.49C293.2 66.23 296.29 64.6 300.29 64.02C304.08 63.49 307.3 62.84 308.68 62.11V66.35C308.68 70.87 305.1 74.13 299.6 74.13Z"/>' +
    '<path fill="#65E4C5" d="M326.9 82H339.95V58.6H364.04V47.76H339.95V33.21H367.38V22H326.9Z M384.38 22H371.86V82H384.38Z M410.46 82.65C423.67 82.65 432.11 73.93 432.11 60.52C432.11 47.07 423.67 38.3 410.46 38.3C397.3 38.3 388.82 47.07 388.82 60.52C388.82 73.97 397.3 82.65 410.46 82.65ZM410.46 72.95C405.08 72.95 401.5 68.26 401.46 60.52C401.46 52.69 405.04 47.96 410.46 47.96C415.8 47.96 419.47 52.73 419.47 60.52C419.47 68.26 415.8 72.95 410.46 72.95Z M445.6 82H458.64L466.47 55.59H466.63L474.38 82H487.46L499.57 38.96H486.97L480 67.2H479.84L472.71 38.96H460.36L453.14 67.29H452.98L446.09 38.96H433.49Z"/>' +
    '</g>';
  return svg;
}
