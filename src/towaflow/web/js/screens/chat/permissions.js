import { api, ApiError, isAbort } from "../../core/api.js";
import { h, icon, toast } from "../../ui/dom.js";
import { SKIPPED_ANSWER, mainOf, noteLinesOf, shortValue, splitRequests } from "./permissions-logic.js";
import { can } from "../../core/state.js";

export { mainOf };

// Requests of an Agent that asks a person for something while it works (a permission to allow or deny, a question to
// answer), shown inside the Chat or Job that owns them. This is a view of what the TowaFlow API reports: nothing is
// sent unless the person presses a button, and a reply counts only after the API confirms it. `path` is the Chat or the Job (".../chats/3", ".../jobs/7").

// A question that is no longer open, as a quiet block of the conversation's log: each question with what was answered to it.
export function questionLog(r) {
  const answers = r.response?.answers || [];
  const items = r.payload.questions.map((q, i) => {
    const raw = answers[i] || [];
    const skipped = raw.length === 1 && raw[0] === SKIPPED_ANSWER;
    const given = skipped ? SKIPPED_ANSWER : raw.map(shortValue).join(", ");
    return h("li", { class: "q-item" },
      h("span", { class: "q-text", "data-testid": "question-log-text" }, shortValue(q.question)),
      given ? h("span", { class: skipped ? "q-answer q-skipped" : "q-answer", "data-testid": "question-log-answer" }, given) : null);
  });
  return h("div", { class: `log-line perm-done q-log q-${r.state}`, "data-testid": "question-log" }, h("ul", { class: "q-list" }, ...items));
}

// The quiet lines under it: what the Agent said about it, and the targets when they add to the command.
function notes(p, main) {
  return noteLinesOf(p, main).map((line) => h("p", { class: "perm-note" }, line));
}

// `onPending(count)` tells how many requests of either kind wait for a person now, so the screen can keep its message
// box closed while the Agent waits.
export function permissionCards(path, onChange = null, onPending = null) {
  const element = h("section", { class: "perms hidden", "aria-label": "Agent questions" });
  const popup = h("section", { class: "perm-popup hidden", role: "alert", "aria-label": "Agent permission request" });
  let requests = [];
  const submitting = new Set();  // request ids whose decision is on its way from this browser
  const notifiedDeliveryFailed = new Set();  // request ids whose delivery_failed state was already toasted
  const drafts = new Map();  // request id -> { step, items }: the step shown and the answers chosen or typed so far, kept while the cards repaint
  const live = h("span", { class: "sr-only", role: "status", "aria-live": "polite" });  // says which step of the question is shown
  let shown = null;  // the question the card above the message box is about, else null
  let inflight = null;
  let stale = false;

  // Reading and showing are two steps, so a screen can show the requests in the same step as the rest of what it read.
  // A read that was asked for before the one already shown is dropped: an older answer never replaces a newer one.
  let issued = 0;
  let shownRead = 0;
  const readOf = new WeakMap();  // the list -> the number of the read that returned it
  async function fetchRequests() {
    const n = ++issued;
    try {
      const res = await api("GET", path + "/requests");
      const list = res.items || [];
      readOf.set(list, n);
      return list;
    } catch (_) {
      return null;  // uncertainty is never turned into an answer: the cards stay as they were
    }
  }
  function applyRequests(list) {
    if (!list || (readOf.get(list) ?? 0) < shownRead) return;
    shownRead = readOf.get(list) ?? shownRead;
    requests = list;
    paint();  // always: the cards also show what this browser sent and what went wrong, and keep typed answers (`drafts`)
  }

  // One read at a time: a call while one runs asks for another read after it (so the answer to a decision is never the
  // result of a read that started before it) and gets the same promise. The result is the requests, or null when
  // they could not be read.
  function refresh() {
    if (inflight) { stale = true; return inflight; }
    inflight = (async () => {
      try {
        let list = null;
        do {
          stale = false;
          list = await fetchRequests();
          if (!list) return null;
          applyRequests(list);
        } while (stale);
        return requests;
      } finally {
        inflight = null;
      }
    })();
    return inflight;
  }

  async function decide(request, body) {
    if (submitting.has(request.id)) return;
    submitting.add(request.id);
    paint();
    try {
      await api("POST", `${path}/requests/${request.id}/reply`, body);
    } catch (error) {
      if (isAbort(error)) { /* the screen was left */ }
      else if (error instanceof ApiError && error.status === 400) toast(error.message || "That reply is not valid.", true);
      else if (error instanceof ApiError && error.status === 409) toast("This request was already answered or is no longer waiting.");
      else if (error instanceof ApiError && error.status === 502) {
        notifiedDeliveryFailed.add(request.id);
        toast("The Agent did not accept the reply. You can send it again.", true);
      } else {
        toast(error.message || "The reply could not be sent. Nothing was approved.", true);
      }
    }
    submitting.delete(request.id);
    await refresh();   // the record, not the click, says what happened
    onChange?.();
  }

  // Replying needs `work` in the Workspace, and "Allow always" (a saved rule) needs `manage`; the server checks too.
  const mayReply = (_decision) => can("user");
  const button = (request, decision, text, busy, extra = "", title = null) => h("button", {
    type: "button", class: "btn " + extra, disabled: busy || !mayReply(decision), "data-decision": decision,
    title: mayReply(decision) ? title : decision === "allow_always" ? "Needs the manage role in this Workspace" : "Needs the work role in this Workspace",
    onclick: () => decide(request, { decision }),
  }, text);

  function card(request) {
    const busy = submitting.has(request.id) || request.state === "delivering";
    const p = request.payload;
    const main = mainOf(p);
    const rule = p.supports_remember && p.remember_rule ? p.remember_rule : null;
    const allowAlwaysTitle = rule
      ? `Allow always saves "${rule.label}" to this Workspace's Permissions list. You can remove it anytime in Settings → Permissions.`
      : null;
    return h("div", { class: "perm-card", "data-testid": "permission-card", "data-request": request.id, "aria-busy": String(busy) },
      h("h4", null, "Permission requested"),
      h("div", { class: "perm-body" }, h("pre", { class: "perm-code" }, main.text), ...notes(p, main)),
      h("div", { class: "perm-actions", role: "group", "aria-label": "Decide on this permission" },
        button(request, "allow_once", "Allow once", busy, "primary"),
        rule && can("user") ? button(request, "allow_always", "Allow always", busy, "", allowAlwaysTitle) : null,
        button(request, "deny", "Deny", busy, "danger")));
  }

  // A question is a card above the message box, one step at a time: Question 1 … Question N, then a review step.
  // The message box is where a free-text answer is typed and its button moves on (see bindComposer); a choice is made in
  // the card. What was chosen or typed stays while the person moves between the steps.
  const draftOf = (request) => {
    const questions = request.payload.questions;
    if (!drafts.has(request.id)) drafts.set(request.id, { step: 0, items: questions.map(() => ({ chosen: [], text: "" })) });
    return drafts.get(request.id);
  };
  const isText = (q) => Boolean(q.custom) || !(q.choices || []).length;
  const answerOf = (q, mine) => {
    const extra = mine.text.trim();
    return q.multiple ? [...mine.chosen, ...(extra ? [extra] : [])] : (extra ? [extra] : mine.chosen.slice(0, 1));
  };
  const answersOf = (request) => request.payload.questions.map((q, index) => answerOf(q, draftOf(request).items[index]));
  const busyOf = (request) => submitting.has(request.id) || request.state === "delivering";

  function goStep(request, step) {
    const draft = draftOf(request);
    const last = request.payload.questions.length;
    draft.step = Math.max(0, Math.min(last, step));
    paint();
    live.textContent = draft.step === last ? "Review your answers" : `Question ${draft.step + 1} of ${last}`;
  }

  function submitAnswers(request) {
    if (busyOf(request)) return;
    const given = answersOf(request).map((a) => (a.length ? a : [SKIPPED_ANSWER]));
    decide(request, { answers: given });
  }

  // What the message box and its button should be now (null when no question is shown to this credential).
  function questionState() {
    const request = shown;
    if (!request || !can("user")) return null;
    const questions = request.payload.questions;
    const draft = draftOf(request);
    const busy = busyOf(request);
    if (draft.step >= questions.length) {
      return { key: `${request.id}:review`, kind: "review", text: "", busy, placeholder: "Check your answers above, then send them",
        advance: { enabled: !busy, icon: "send", label: "Send answers" } };
    }
    const q = questions[draft.step];
    const mine = draft.items[draft.step];
    const text = isText(q);
    return { key: `${request.id}:${draft.step}`, kind: text ? "text" : "choice", text: text ? mine.text : "", busy,
      placeholder: text ? ((q.choices || []).length ? "Or type your own answer" : "Type your answer") : "Choose an option above…",
      advance: { enabled: text && mine.text.trim() !== "" && !busy, icon: "send", label: "Next" } };
  }

  // The message box asked to move on (its button, or Ctrl+Enter).
  function advance() {
    const state = questionState();
    if (!state || !state.advance.enabled) return;
    if (state.kind === "review") submitAnswers(shown); else goStep(shown, draftOf(shown).step + 1);
  }

  // Text typed in the message box answers the question shown: for a single answer it replaces a choice.
  function typed(value) {
    const request = shown;
    if (!request) return;
    const draft = draftOf(request);
    if (draft.step >= request.payload.questions.length) return;
    const q = request.payload.questions[draft.step];
    const mine = draft.items[draft.step];
    mine.text = value;
    if (!q.multiple && value.trim()) mine.chosen = [];
    paint();
  }

  function questionCard(request) {
    const busy = busyOf(request);
    const questions = request.payload.questions;
    const draft = draftOf(request);
    const last = questions.length;
    const reviewing = draft.step >= last;
    const head = h("div", { class: "ask-head" },
      h("h4", null, reviewing ? "Send these answers?" : questions[draft.step].question));
    let body = null;
    if (reviewing) {
      const given = answersOf(request);
      body = h("div", { class: "ask-review" },
        ...questions.map((q, index) => h("button", { type: "button", class: "ask-row", disabled: busy, onclick: () => goStep(request, index) },
          h("strong", null, q.header || q.question),
          given[index].length ? h("span", null, given[index].map(shortValue).join(", ")) : h("span", { class: "ask-skipped" }, "Skipped"))));
    } else {
      const q = questions[draft.step];
      const mine = draft.items[draft.step];
      const name = `q${request.id}-${draft.step}`;
      const choices = (q.choices || []).map((c) => {
        const input = h("input", { type: q.multiple ? "checkbox" : "radio", name, value: c.label, disabled: busy || !can("user") });
        input.checked = mine.chosen.includes(c.label);
        input.addEventListener("change", () => {
          if (q.multiple) {
            mine.chosen = input.checked ? [...mine.chosen, c.label] : mine.chosen.filter((v) => v !== c.label);
            paint();
          } else {   // one answer: the choice replaces what was typed, and the next step opens
            mine.chosen = [c.label];
            mine.text = "";
            goStep(request, draft.step + 1);
          }
        });
        return h("label", { class: "ask-choice" }, input, h("span", null, c.label, c.description ? h("small", { class: "meta" }, ` ${c.description}`) : null));
      });
      if (choices.length) body = h("fieldset", { class: "ask-field", "aria-label": q.question }, ...choices);
    }
    const answered = !reviewing && (draft.items[draft.step].chosen.length > 0 || draft.items[draft.step].text.trim() !== "");
    const foot = h("div", { class: "ask-foot" },
      h("div", { class: "ask-nav" },
        h("button", { type: "button", class: "iconbtn small ask-prev", title: "Previous", "aria-label": "Previous", disabled: draft.step === 0 || busy, onclick: () => goStep(request, draft.step - 1) }, icon("chevron")),
        h("span", { class: "ask-progress", "data-testid": "question-progress" }, reviewing ? "Review" : `${draft.step + 1} / ${last}`),
        h("button", { type: "button", class: "iconbtn small ask-next", title: "Next", "aria-label": "Next question", disabled: reviewing || busy, onclick: () => goStep(request, draft.step + 1) }, icon("chevron"))),
      reviewing ? null : h("button", { type: "button", class: answered ? "btn small primary ask-action" : "btn small ask-action", disabled: busy, onclick: () => goStep(request, draft.step + 1) }, answered ? "Continue" : "Skip"));
    return h("div", { class: "perm-card ask-card", "data-testid": "question-card", "data-request": request.id, "aria-busy": String(busy) }, head, body, foot);
  }

  // One card above the message box at a time, the oldest request the Agent waits on: a permission, or a question
  // (its steps are in questionCard). A decided permission is not kept; an answered question stays as a line in the
  // conversation until the turn ends and the saved log shows it.
  let cutoff = null;  // the time of the last saved message: questions after it are not in the saved log yet
  const setCutoff = (at) => { if (cutoff === at) return; cutoff = at; paint(); };
  let doneKey = "";
  let popupKey = "";
  function paint() {
    const { open, done } = splitRequests(requests, cutoff);
    const doneNow = done.map((r) => `${r.id}:${r.state}`).join(",");
    if (doneNow !== doneKey) {  // a card that is the same is not drawn again
      doneKey = doneNow;
      element.classList.toggle("hidden", !done.length);
      element.replaceChildren(...done.map(questionLog));
    }
    const first = open[0] || null;
    if (first && first.state === "delivery_failed" && !submitting.has(first.id) && !notifiedDeliveryFailed.has(first.id)) {
      notifiedDeliveryFailed.add(first.id);
      toast("The Agent did not accept the reply. You can send it again.", true);
    }
    shown = first && first.kind === "question" ? first : null;
    const popupNow = !first ? "" : [first.id, first.state, submitting.has(first.id), can("user"), shown ? JSON.stringify([draftOf(shown).step, draftOf(shown).items.map((i) => [i.chosen, Boolean(i.text.trim())])]) : ""].join("|");
    if (popupNow !== popupKey) {
      popupKey = popupNow;
      popup.classList.toggle("hidden", !first);
      popup.classList.toggle("asking", Boolean(shown));
      popup.setAttribute("role", shown ? "group" : "alert");
      popup.setAttribute("aria-label", shown ? "Agent question" : "Agent permission request");
      popup.replaceChildren(...(first ? [shown ? questionCard(first) : card(first)] : []), live);
    }
    onPending?.(open.length);
    api_.onComposer?.();
  }

  const api_ = { element, popup, refresh, fetchRequests, applyRequests, setCutoff, question: questionState, advance, typed, onComposer: null };
  return api_;
}

// The message box of a screen while a question is shown: a free-text step takes the answer typed in it and its button
// moves on; a choice or review step closes it. `base()` says what the box is otherwise ({ disabled, placeholder,
// sendDisabled }); `onUpdate` runs after each change of the box (the screen's controls follow it). What was typed for a message before the question came is kept and put back afterwards.
export function bindComposer(cards, { input, send, base, onUpdate = null }) {
  let active = false;
  let saved = "";
  let lastKey = null;
  let currentMode = "send";
  const original = { label: send.getAttribute("aria-label"), title: send.title, nodes: [...send.childNodes].map((n) => n.cloneNode(true)) };
  const resize = () => { input.style.height = "auto"; if (input.value) input.style.height = `${input.scrollHeight}px`; };
  function setSendMode(mode) {
    if (mode === currentMode) return;
    currentMode = mode;
    if (mode === "stop") {
      send.classList.remove("primary");
      send.classList.add("composer-stop");
      send.replaceChildren(icon("stop"));
      send.setAttribute("aria-label", "Stop");
      send.title = "Stop";
    } else {
      send.classList.remove("composer-stop");
      send.classList.add("primary");
      send.replaceChildren(...original.nodes.map((n) => n.cloneNode(true)));
      if (original.label !== null) send.setAttribute("aria-label", original.label);
      send.title = original.title;
    }
  }
  function update() {
    const q = cards.question();
    if (q) {
      if (!active) { saved = input.value; active = true; lastKey = null; }
      currentMode = "question";
      send.classList.remove("composer-stop");
      send.classList.add("primary");
      if (q.key !== lastKey) { lastKey = q.key; input.value = q.text; resize(); }
      input.disabled = q.kind !== "text" || q.busy;
      input.placeholder = q.placeholder;
      send.disabled = !q.advance.enabled;
      send.replaceChildren(icon(q.advance.icon));
      send.setAttribute("aria-label", q.advance.label);
      send.title = `${q.advance.label} (Ctrl+Enter)`;
      onUpdate?.();
      return;
    }
    if (active) {
      active = false; input.value = saved; saved = ""; lastKey = null; resize();
      currentMode = "";
    }
    const idle = base();
    setSendMode(idle.mode === "stop" ? "stop" : "send");
    input.disabled = idle.disabled;
    input.placeholder = idle.placeholder;
    send.disabled = idle.sendDisabled;
    onUpdate?.();
  }
  input.addEventListener("input", () => { if (active) cards.typed(input.value); });
  cards.onComposer = update;
  update();
  // True when the question took the action (the button or Ctrl+Enter), so the screen does not also send a message.
  return { update, handle: () => { if (!cards.question()) return false; cards.advance(); return true; } };
}
