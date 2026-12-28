import { confirmDialog, h, hasOpenModalOrPopup, icon } from "../ui/dom.js";
import { panelGrip, panelToggle, setCollapsed } from "./panel-controls.js";

// The right panel of every screen has the same parts, top to bottom:
//   1. the header: the narrow-screen back button, the title, the tool buttons of the item (Pin, Edit, Preview, the menu) and, at
//      the right end, the one button that closes the panel: on a list screen the close button, on the Chat the fold button;
//   2. the body: labelled fields; Save and Cancel are its last children, while editing;
//   3. the footer: read-only extras.
// The panel of a list screen is a details panel: it is closed (not in the layout) until an item is chosen, or New is pressed;
// then it is a column beside the center panel (52rem at most, giving way to the center panel), or the only panel on a
// narrow screen (style.css). Close, Esc and dragging the panel's edge past its minimum width leave the item. A `fixed` panel
// (the Chat's Tasks) is closed when the Chat is entered, opened and folded by the fold button, and stays as the person left it
// from one Chat to another.
// The shell creates the panel once per screen (`createRightPanel`); a screen fills it with `setRight`.
let parts = null;
let isOpen = false;       // the details of the shell's panel are open
let lastTitle = [];       // what the center header's breadcrumb ends with while they are open
let tailSink = (_nodes) => {};  // the shell draws the breadcrumb's last part
export const setTailSink = (fn) => { tailSink = fn; };

// A pane of the same parts that is not the shell's: `folds: false` leaves out the resize grip
// (the settings screen has its own pane). Pass the result as the last argument of the functions below.
export function createPane({ folds = true } = {}) {
  const back = h("button", { type: "button", class: "iconbtn small back header-icon", hidden: true }, icon("back"));
  const title = h("h2", { class: "panel-title" });
  const tools = h("div", { class: "panel-tools" });
  const close = h("button", { type: "button", class: "iconbtn small header-icon details-close", title: "Close details", "aria-label": "Close details", hidden: true }, icon("close"));
  const fold = folds ? panelToggle("right") : null;  // the Chat's panel: shown (at the right end) instead of the close button
  if (fold) fold.hidden = true;
  const body = h("div", { class: "panel-body" });
  const foot = h("div", { class: "panel-foot" });
  const panel = h("aside", { class: "panel right-panel", "data-testid": "right-panel", "aria-label": "Details", hidden: true },
    h("header", { class: "panel-header" }, back, title, tools, close, ...(fold ? [fold] : [])), body, foot);
  if (folds) panel.append(panelGrip("right", panel));
  return { panel, back, title, tools, close, fold, body, foot };
}

export function createRightPanel() {
  parts = createPane();
  isOpen = false;
  lastTitle = [];
  return parts.panel;
}

// What the form of a pane holds now, by control id (the controls that are not there both times are left out: a tab that
// shows other fields is not a change). A pane with `guard` asks before it closes over an edited form.
const formValues = (panel) => Object.fromEntries([...panel.querySelectorAll(".panel-body input[id], .panel-body select[id], .panel-body textarea[id]")]
  .map((c) => [c.id, c.type === "checkbox" || c.type === "radio" ? String(c.checked) : c.value]));
const edited = (before, now) => Object.keys(before).some((id) => id in now && before[id] !== now[id]);

// What the pane belongs to: the shell, or a pane that is not the shell's.
const frame = (target) => target.panel.closest(".shell");

const real = (nodes) => [].concat(nodes ?? []).flat(Infinity).filter((node) => node !== null && node !== undefined && node !== false);

// Shows the panel with the given content: { title, onBack, backLabel, tools, body, footer, ariaLabel, empty, open, fixed }.
// `empty` is the hint shown when the body has nothing in it; `open` (when given) opens or closes the details; `fixed` keeps
// the panel beside the center panel. `onBack` leaves the item: the narrow screens' back button, the close button and Esc.
export function setRight({ title = null, onBack: leave = null, backLabel = "Back to the list", tools = null, body = [], footer = null, ariaLabel = "Details", empty = null, open = undefined, fixed = false, guard = false, editor = false, crumb = true } = {}, target = parts) {
  if (!target) return;
  const shellNode = frame(target);
  target.panel.setAttribute("aria-label", ariaLabel);
  target.panel.classList.toggle("editor-surface", Boolean(editor));
  target.fixed = fixed;
  target.title.replaceChildren(...real(title));
  let before = null;  // the form as it was drawn, for a guarded pane
  const onBack = leave && guard ? () => { if (before && edited(before, formValues(target.panel))) confirmDialog("Discard unsaved changes?", leave, { ok: "Discard", tone: "danger" }); else leave(); } : leave;
  target.back.hidden = !onBack;
  target.back.onclick = onBack;
  target.back.title = backLabel;
  target.back.setAttribute("aria-label", backLabel);
  target.close.hidden = fixed || !onBack;
  if (target.fold) target.fold.hidden = !fixed;
  target.close.onclick = onBack;
  target.panel.closeHandler = fixed ? null : onBack;  // what Esc does while the details are open
  target.tools.replaceChildren(...real(tools));
  target.body.replaceChildren(...(empty && !real(body).length ? [h("div", { class: "empty" }, empty)] : real(body)));
  target.foot.replaceChildren(...real(footer));
  if (guard) before = formValues(target.panel);
  if (target === parts) lastTitle = crumb ? real(title).map((node) => (node.cloneNode ? node.cloneNode(true) : node)) : [];
  if (fixed) { target.panel.hidden = false; shellNode?.classList.add("has-right"); }
  else setRightOpen(open ?? (target === parts ? isOpen : false), target);
}

// Takes the panel off the screen (a screen that has no details).
export function hideRight(target = parts) {
  if (!target) return;
  target.panel.hidden = true;
  target.panel.classList.remove("editor-surface");
  target.panel.closeHandler = null;
  frame(target)?.classList.remove("has-right", "right-open");
  if (target === parts) { isOpen = false; tailSink(null); }
}

// Opens or closes the details. Closed, the panel is out of the layout and the center panel has all the room.
export function setRightOpen(open, target = parts) {
  if (!target) return;
  const shellNode = frame(target);
  if (!shellNode || target.fixed) return;  // a fixed panel is opened and folded by its toggle
  target.panel.hidden = !open;
  shellNode.classList.toggle("has-right", !!open);
  shellNode.classList.toggle("right-open", !!open);
  if (target === parts) {
    isOpen = !!open;
    setCollapsed("right", !open);  // the list screens share the fold state: an open item is an unfolded panel
    tailSink(open && lastTitle.length ? lastTitle : null);
  }
}

// A menu or a dialog that is open takes the Escape first (a menu closes on it and marks it handled).
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  if (hasOpenModalOrPopup()) return;
  const open = /** @type {any} */ ([...document.querySelectorAll(".shell .right-panel:not([hidden])")].find((panel) => /** @type {any} */ (panel).closeHandler));
  if (!open) return;
  e.preventDefault();  // handled: the settings screen's own Escape (back) must not run too
  open.closeHandler();
});

// Save and Cancel, the last children of the body.
export const rightActions = (...buttons) => h("div", { class: "form-actions" }, ...buttons.filter(Boolean));
