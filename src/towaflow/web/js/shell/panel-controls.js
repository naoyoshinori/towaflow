import { h, icon } from "../ui/dom.js";

// The left and the right panel can be folded and resized, on wide screens only. They share this one implementation; the
// drag handle is on the edge that faces the center panel, and dragging a panel narrower than its minimum folds it.
// The widths are remembered in this browser. The left panel's fold is too; the right panel always starts closed (on
// load and on arriving from another screen) and its open state lives in memory only.
const PANELS = {
  left: { noun: "sidebar", min: 160, max: 480, fallback: 320 },  // 10rem .. 30rem, 20rem by default; dragging below the minimum folds it
  right: { noun: "details", min: 480, max: 960, fallback: 832 },  // 30rem .. 60rem, 52rem by default
};

const keep = (key, value) => {
  try {
    if (value === undefined) return localStorage.getItem(`towaflow.${key}`);
    localStorage.setItem(`towaflow.${key}`, String(value));
  } catch (_) { /* storage may be blocked */ }
  return null;
};

const clamp = (name, value) => Math.min(PANELS[name].max, Math.max(PANELS[name].min, Math.round(value)));

const state = Object.fromEntries(Object.entries(PANELS).map(([name, panel]) => {
  const saved = Number(keep(`${name}.width`)) || panel.fallback;
  return [name, { collapsed: name === "right" ? true : keep(`${name}.collapsed`) === "1", width: saved ? clamp(name, saved) : null }];
}));

export function applyPanels() {
  for (const [name, panel] of Object.entries(state)) {
    document.body.classList.toggle(`${name}-collapsed`, panel.collapsed);
    if (panel.width) document.documentElement.style.setProperty(`--${name}-w`, `${panel.width}px`);
    else document.documentElement.style.removeProperty(`--${name}-w`);
  }
}

function refreshToggles(name) {
  const text = `${state[name].collapsed ? "Expand" : "Collapse"} ${PANELS[name].noun}`;
  for (const button of document.querySelectorAll(`.panel-toggle[data-panel="${name}"]`)) {
    if (button instanceof HTMLElement) button.title = text;
    button.setAttribute("aria-label", text);
    button.setAttribute("aria-expanded", String(!state[name].collapsed));
  }
}

export function setCollapsed(name, collapsed) {
  state[name].collapsed = collapsed;
  if (name !== "right") keep(`${name}.collapsed`, collapsed ? "1" : "0");  // the right panel's state is not remembered
  applyPanels();
  refreshToggles(name);
}

// A folded left panel opens on a click anywhere in it (the fold button of the header does its own toggling, and the end of a drag is no click), so a click
// never reaches a link or a section head of the folded strip. The fold exists on wide screens only.
export function openFoldedOnClick(panel) {
  panel.addEventListener("click", (e) => {
    if (!state.left.collapsed || !matchMedia("(min-width: 53.8125rem)").matches || e.target.closest(".panel-toggle, .panel-grip")) return;
    e.preventDefault();
    e.stopPropagation();
    setCollapsed("left", false);
  }, true);
}

// The right panel is closed again when a screen is entered from another kind of screen (a Chat to another Chat keeps it).
export const closeRightPanel = () => setCollapsed("right", true);

// The fold button of a panel's header.
export function panelToggle(name) {
  const button = h("button", { type: "button", class: "iconbtn small panel-toggle header-icon", "data-panel": name, onclick: () => {
    setCollapsed(name, !state[name].collapsed);
  } }, icon("panel"));
  const text = `${state[name].collapsed ? "Expand" : "Collapse"} ${PANELS[name].noun}`;
  button.title = text;
  button.setAttribute("aria-label", text);
  button.setAttribute("aria-expanded", String(!state[name].collapsed));
  return button;
}

// The drag handle on a panel's inner edge. Arrow keys resize, Home and a double click restore the default.
export function panelGrip(name, panel) {
  const spec = PANELS[name];
  // Dragging toward the center panel narrows the panel that is on the far side of it, and widens the near one.
  const widthAt = (clientX) => {
    const box = panel.getBoundingClientRect();
    return name === "left" ? clientX - box.left : box.right - clientX;
  };
  // The left panel leaves the center panel at least 360px; the right one is a drawer over the center panel and can take all of it.
  const room = () => {
    const frame = panel.closest(".shell");
    if (!frame) return spec.max;
    const total = frame.getBoundingClientRect().width;
    if (name === "left") return total - 360;
    return Math.floor(total - (state.left.collapsed ? 64 : state.left.width));
  };
  const setWidth = (value, save) => {
    state[name].width = Math.min(room(), clamp(name, value));
    applyPanels();
    grip.setAttribute("aria-valuenow", String(state[name].width));
    if (save) keep(`${name}.width`, state[name].width);
  };
  const reset = () => {
    state[name].width = spec.fallback;
    keep(`${name}.width`, spec.fallback ?? "");
    applyPanels();
    grip.removeAttribute("aria-valuenow");
  };
  const grip = h("div", { class: "panel-grip", "data-panel": name, role: "separator", "aria-orientation": "vertical", tabindex: "0",
    "aria-label": `${spec.noun[0].toUpperCase()}${spec.noun.slice(1)} width`,
    "aria-valuemin": String(spec.min), "aria-valuemax": String(spec.max),
    onpointerdown: (e) => {
      e.preventDefault();
      grip.setPointerCapture(e.pointerId);
      document.body.classList.add("panel-dragging");
      const move = (ev) => {
        const wanted = widthAt(ev.clientX);
        // Pulled narrower than the minimum, the panel closes; the remembered width stays the last one that fitted.
        // `stop` comes first: it releases the pointer and the drag state before a close that may ask a question.
        if (wanted < spec.min) {
          stop();
          if (name === "right" && panel.closeHandler) panel.closeHandler();  // a details panel: the same as its close button
          else if (name === "left" || !panel.closeHandler) setCollapsed(name, true);
          return;
        }
        setWidth(wanted, false);
      };
      const stop = () => {
        grip.removeEventListener("pointermove", move);
        grip.removeEventListener("pointerup", stop);
        grip.removeEventListener("pointercancel", stop);
        document.body.classList.remove("panel-dragging");
        if (state[name].width) keep(`${name}.width`, state[name].width);
      };
      grip.addEventListener("pointermove", move);
      grip.addEventListener("pointerup", stop);
      grip.addEventListener("pointercancel", stop);
    },
    onkeydown: (e) => {
      const widen = name === "left" ? "ArrowRight" : "ArrowLeft";
      const narrow = name === "left" ? "ArrowLeft" : "ArrowRight";
      const current = state[name].width || Math.round(panel.getBoundingClientRect().width);
      if (e.key === widen) { e.preventDefault(); setWidth(current + 16, true); }
      else if (e.key === narrow) { e.preventDefault(); setWidth(current - 16, true); }
      else if (e.key === "Home") { e.preventDefault(); reset(); }
    },
    ondblclick: reset });
  if (state[name].width) grip.setAttribute("aria-valuenow", String(state[name].width));
  return grip;
}
