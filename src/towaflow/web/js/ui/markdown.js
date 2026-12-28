import { copyIconButton, h } from "./dom.js";
import { marked } from "../../vendor/marked.esm.js";
import DOMPurify from "../../vendor/purify.esm.js";

// Markdown to DOM, for Task content and the Agent's messages. marked turns the text into HTML, DOMPurify then keeps
// only safe markup (no scripts, no forms, no styles; images only by http or https; http, https and mailto links only), and the
// result is handed over as nodes, never as a string. Diagrams in ```mermaid blocks are drawn by mermaid, loaded on first use.
const SAFE = {
  RETURN_DOM_FRAGMENT: true,
  ALLOWED_URI_REGEXP: /^(?:https?|mailto):/i,
  ADD_URI_SAFE_ATTR: ["type"],
  FORBID_TAGS: ["picture", "source", "style", "form", "button", "textarea", "select", "iframe", "svg", "math"],
  FORBID_ATTR: ["style", "srcset"],
};
marked.setOptions({ gfm: true, breaks: false });

// Links open in a new tab and keep the opener out of reach.
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A" && node.hasAttribute("href")) {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
  if (node.tagName === "IMG") {
    node.setAttribute("loading", "lazy");
    node.setAttribute("referrerpolicy", "no-referrer");
  }
  if (node.tagName === "INPUT") {
    if (node.getAttribute("type")?.toLowerCase() !== "checkbox") {
      node.remove();
      return;
    }
    node.setAttribute("disabled", "");
  }
});

let mermaidReady = null;
function loadMermaid() {
  mermaidReady ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = new URL("../../vendor/mermaid.min.js", import.meta.url).href;
    script.onload = () => {
      globalThis.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "default", fontFamily: "inherit" });
      resolve(globalThis.mermaid);
    };
    script.onerror = () => { mermaidReady = null; reject(new Error("mermaid did not load")); };
    document.head.append(script);
  });
  return mermaidReady;
}

let diagrams = 0;
// A diagram that cannot be drawn (a syntax error) stays as the source text.
async function drawDiagram(block, source) {
  try {
    const mermaid = await loadMermaid();
    const { svg } = await mermaid.render(`diagram-${++diagrams}`, source);
    const holder = h("div", { class: "diagram", role: "img", "aria-label": "Diagram" });
    holder.append(new DOMParser().parseFromString(svg, "image/svg+xml").documentElement);
    block.replaceWith(holder);
  } catch (_) { /* the code block stays */ }
}

// A code block gets a Copy button; it sits outside the <pre> so that it stays put while a wide line scrolls.
function addCopyButton(code) {
  const pre = code.parentElement;
  const copy = copyIconButton("Copy code", () => code.textContent || "", { class: "small code-copy" });
  const block = h("div", { class: "code-block", "data-testid": "code-block" });
  pre.replaceWith(block);
  block.append(pre, copy);
}

// `diagrams: false` leaves mermaid blocks as code, for text that is still arriving and changes with every redraw.
export function renderMarkdown(source, { diagrams = true } = {}) {
  const root = h("div", { class: "markdown", "data-testid": "markdown-body" });
  root.append(DOMPurify.sanitize(marked.parse(String(source || ""), { async: false }), SAFE));
  for (const code of root.querySelectorAll("pre > code")) {
    if (diagrams && code.classList.contains("language-mermaid")) { drawDiagram(code.parentElement, code.textContent); continue; }
    addCopyButton(code);
  }
  return root;
}
