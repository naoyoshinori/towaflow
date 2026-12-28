// Problems with a form's input, shown at the input that has them (docs/design/validation.md, "Input Validation Policy
// field"). The server names the request field of a 400 or 409 (`error.fields`); an input whose `.field` wrapper carries
// the same `data-field` gets a red border, `aria-invalid` and the message under it, and the first one takes the focus.
// A problem the server did not tie to a field the form has is shown in a toast, as before.
import { ApiError, isAbort } from "../core/api.js";
import { h, toast } from "./dom.js";

const CONTROLS = "input, select, textarea";

function clear(wrapper) {
  wrapper.classList.remove("invalid");
  wrapper.querySelectorAll(".fe").forEach((note) => note.remove());
  wrapper.querySelectorAll(CONTROLS).forEach((control) => {
    control.removeAttribute("aria-invalid");
    control.removeAttribute("aria-describedby");
  });
}

// Clear all inline field errors within a form container.
export function clearFieldErrors(form) {
  form?.querySelectorAll("[data-field].invalid").forEach(clear);
}

// The nearest ancestor of `anchor` (a button, say) that holds fields; the form the button belongs to.
function formOf(anchor) {
  for (let node = anchor; node; node = node.parentElement) if (node.querySelector("[data-field]")) return node;
  return null;
}

// Mark the fields the form has and return the problems it has no field for.
export function showFieldErrors(form, fields) {
  const unmatched = [];
  let first = null;
  clearFieldErrors(form);
  for (const { name, message } of fields) {
    const wrapper = form.querySelector(`[data-field="${CSS.escape(name)}"]`);
    const control = wrapper && wrapper.querySelector(CONTROLS);
    if (!control) { unmatched.push({ name, message }); continue; }
    if (wrapper.querySelector(".fe")) continue;  // one message per field
    const note = h("p", { class: "fe", "data-testid": "field-error", role: "alert" }, message);
    note.id = `${control.id || `f-${name}`}-error`;
    wrapper.classList.add("invalid");
    control.after(note);  // right under the input, above any hint
    control.setAttribute("aria-invalid", "true");
    control.setAttribute("aria-describedby", note.id);
    control.addEventListener("input", () => clear(wrapper), { once: true });
    first = first || control;
  }
  if (first) first.focus();
  return unmatched;
}

// Run `fn` (a request made from `anchor`'s form). A failure the server ties to the form's fields is shown there.
export async function attemptForm(anchor, fn) {
  const form = formOf(anchor);
  clearFieldErrors(form);
  try {
    return await fn();
  } catch (error) {
    if (isAbort(error)) return undefined;
    const fields = error instanceof ApiError ? error.fields : [];
    const unmatched = form && fields.length ? showFieldErrors(form, fields) : fields;
    if (!fields.length) toast(error.message || String(error), true);
    else if (unmatched.length) toast(unmatched.map((field) => field.message).join(" "), true);
    return undefined;
  }
}
