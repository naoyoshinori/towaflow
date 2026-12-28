import { h } from "../ui/dom.js";
import { openSystemSettings } from "./settings/settings-screen.js";
import { can } from "../core/state.js";
import { shell } from "../shell/shell.js";

// The screen when there is no Workspace to show: where to add one.
export async function homeView() {
  const view = shell("home");
  const mayAdd = can("admin", null);
  view.replaceChildren(h("section", { class: "home page-padded", "aria-label": "Home" },
    h("h2", null, "No workspace yet"),
    h("p", { class: "meta" }, mayAdd ? "Add a Workspace in System settings to start." : "Ask someone who manages TowaFlow to add a Workspace."),
    mayAdd ? h("button", { type: "button", class: "btn primary", onclick: () => openSystemSettings("workspaces") }, "Open System settings") : null));
}
