import { setMe } from "../core/state.js";
import { currentHash } from "../core/router.js";
import { ApiError, api, stopWatching } from "../core/api.js";
import { closeEvents } from "../core/events.js";
import { app, brandLogo, h } from "../ui/dom.js";

// The page keeps no token. A token is sent once, to /auth/session, which answers with a session cookie the page
// cannot read; after that every request carries the cookie. The token never goes into localStorage, sessionStorage
// or a variable that outlives the request.
export async function startSession(token) {
  const response = await fetch("/api/v1/auth/session", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Authorization": `Bearer ${token.trim()}` },
  });
  if (!response.ok) {
    let data = null;
    try { data = await response.json(); } catch (_) { /* empty body */ }
    throw new ApiError(data?.error?.message || "That token was not accepted. It may be wrong, revoked or expired.", data?.error?.code || "unauthorized", response.status);
  }
}

// The address `towaflow start` prints carries the start-up token in the fragment (#token=...). The fragment is never
// sent to a server; it is removed from the address bar before anything else happens, then used once.
export function takeFragmentToken() {
  const match = /^#token=(.*)$/.exec(currentHash());
  if (!match) return null;
  history.replaceState(null, "", location.pathname + location.search);
  try { return decodeURIComponent(match[1]); } catch (_) { return match[1]; }
}

export function loginPage(message) {
  stopWatching();
  closeEvents();
  setMe(null);
  const input = h("input", { id: "login-token", "data-testid": "sign-in-token", type: "password", autocomplete: "off", spellcheck: "false", required: true, "aria-label": "Token" });
  const note = h("p", { class: "note bad", "data-testid": "sign-in-error", role: "alert", hidden: !message }, message || "");
  const form = h("form", { class: "login", onsubmit: async (event) => {
    event.preventDefault();
    const token = input.value;
    input.value = "";  // the page does not keep it
    try { await startSession(token); } catch (error) { note.hidden = false; note.textContent = error.message; return; }
    window.dispatchEvent(new Event("hashchange"));  // app.js shows the screen the address names; route() is not visible here
  } },
    h("div", { class: "field" }, h("label", { for: "login-token" }, "Token"), input),
    h("div", { class: "actions" }, h("button", { class: "btn primary", "data-testid": "sign-in-submit", type: "submit" }, "Sign in")));
  const header = h("header", { class: "panel-header gate-header" },
    h("a", { class: "brand", href: "#/", "aria-label": "TowaFlow" }, brandLogo()));
  const body = h("div", { class: "gate-body" },
    h("div", { class: "gate", "data-testid": "sign-in-card" },
      h("h2", null, "Sign in"),
      h("p", null, "Sign in with a token. The address shown by ", h("code", null, "towaflow start"), " signs you in by itself; otherwise paste the start-up token from the daemon's output, or a token made under Settings → Tokens."),
      note, form));
  app.replaceChildren(h("div", { class: "gate-page", "data-testid": "sign-in-page" }, header, body));
  input.focus();
}

export async function signOut() {
  try { await api("POST", "/auth/logout", {}); } catch (_) { /* already signed out */ }
  setMe(null);
  stopWatching();
  closeEvents();
  loginPage();
}
