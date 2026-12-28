import { api, attempt, isAbort, registerStopper } from "../../core/api.js";
import { listWorkflows } from "../../core/api-client.js";
import { createLatestGuard } from "../../core/async.js";
import { navigate, queueJobRoute } from "../../core/router.js";
import { watch, watchNow } from "../../core/events.js";
import { JOB_ASKING, JOB_RUNNING, JOB_WAITING, jobFingerprint, queueFingerprint, taskFingerprint } from "../../core/common.js";
import { closePopup, confirmDialog, editableTitle, h, icon, iconButton, isEditingInlineTitle, openChipMenu, toast } from "../../ui/dom.js";
import { presetMenuItems } from "../chat/chat-composer.js";
import { invalidatePresetsCache, loadPresets } from "../../core/presets.js";
import { setRight, setRightOpen } from "../../shell/right-panel.js";
import { openTaskModal } from "../tasks/task-modal.js";
import { createTaskDetailPanel, useTaskModal } from "../tasks/task-detail-panel.js";
import { refreshQueueList, setCrumb, shell } from "../../shell/shell.js";
import { can, currentWorkspace, inWorkspace, listPath, workspaceUrl, setWorkspaceQueues } from "../../core/state.js";

const RUNNING = JOB_RUNNING;  // the Job that occupies the Queue's slot
const WAITING = JOB_WAITING;  // both are in the Queue's order; the lanes Waiting and On hold split them
const ORDER = "/order";
const LANES = [["running", "Running"], ["queued", "Waiting"], ["on_hold", "On hold"]];

function queueStatusNodes(q, { waiting = false, onWaitingClick = null } = {}) {
  if (waiting) {
    const msg = onWaitingClick
      ? h("button", { type: "button", class: "qwait-msg", onclick: onWaitingClick }, "Reply needed")
      : h("span", { class: "qwait-msg" }, "Reply needed");
    return [h("span", { class: "status-pill s-waiting" }, "Waiting"), msg];
  }
  if (q.state === "running") {
    return [h("span", { class: "status-pill s-running" }, "Running")];
  }
  return [h("span", { class: "status-pill s-stopped" }, "Stopped")];
}

export async function queueView(number) {
  const view = shell(`queue:${number}`);
  let selected = null;        // the Job number shown in the details
  let detailsOpen = false;    // the right panel is open: a Job was chosen
  let busy = false;           // a drag or a request is in progress: a change notification does not repaint
  let last = null;
  let data = null;            // { queue, jobs }
  let presets = [];
  let workflows = [];
  let shownTaskKey = null;    // last rendered Task snapshot in the right panel
  let stickyObserver = null;
  const stopSticky = () => { stickyObserver?.disconnect(); stickyObserver = null; };
  registerStopper(stopSticky);

  const queueNameView = () => {  // the last part of the breadcrumb, edited in place like a Chat title
    const current = data.queue.name;
    if (!can("user")) return h("span", { class: "title-text" }, current);  // renaming a Queue needs user
    return editableTitle({ text: current, hint: "Rename queue", label: "Queue name", onDone: () => load(true),
      onSave: async (value) => {
        if (!await attempt(() => api("PATCH", inWorkspace(currentWorkspace, "queues", number), { name: value }))) return;
        setWorkspaceQueues((await api("GET", listPath(currentWorkspace, "queues"))).items);
        refreshQueueList(`queue:${number}`);
        toast("Queue renamed");
      } });
  };
  const closeDetails = () => { detailsOpen = false; selected = null; shownTaskKey = null; paint(); };
  const taskPanel = createTaskDetailPanel({
    onChanged: () => { shownTaskKey = null; load(true); },
    onBack: closeDetails,
    onDeleted: () => { detailsOpen = false; selected = null; shownTaskKey = null; load(true); },
    backLabel: "Back to the Queue",
  });
  const main = h("section", { class: "screen", "aria-label": "Queue" });
  view.replaceChildren(main);
  setRight({ ariaLabel: "Task details", open: false, crumb: false });

  const mayOrder = () => can("user");
  const act = (fn, done) => async () => {
    busy = true;
    try { await attempt(async () => { await fn(); if (done) toast(done); }); } finally { busy = false; }
    await load(true);
  };
  const putOrder = (ids) => api("PUT", inWorkspace(currentWorkspace, "queues", number, ORDER), { job_numbers: ids });

  const waitingJobs = () => data.jobs.filter((j) => WAITING.includes(j.state));
  const runningJob = () => data.jobs.find((j) => RUNNING.includes(j.state));
  const laneJobs = (lane) => (lane === "running" ? data.jobs.filter((j) => RUNNING.includes(j.state)) : data.jobs.filter((j) => j.state === lane));
  // Puts `job` right before (or after) `target` in the Queue's order, which holds the Waiting and the On hold Jobs together.
  const place = (job, target, after) => {
    const ids = waitingJobs().map((j) => j.number).filter((n) => n !== job.number);
    ids.splice(ids.indexOf(target.number) + (after ? 1 : 0), 0, job.number);
    return act(() => putOrder(ids));
  };
  const setState = (job, state, done) => act(() => api("PATCH", inWorkspace(currentWorkspace, "jobs", job.number), { state }), done);

  async function select(job) {
    if (job.task_number == null) return;
    if (useTaskModal()) {
      let task = null;
      try { task = await api("GET", inWorkspace(job.workspace_name, "tasks", job.task_number)); } catch (error) { if (!isAbort(error)) toast("The Task could not be loaded", true); return; }
      if (!view.isConnected) return;
      openTaskModal(task, { onChanged: () => { shownTaskKey = null; load(true); } });
      return;
    }
    if (selected !== job.number && taskPanel.isEditing()) {
      if (!(await taskPanel.saveIfDirty())) return;
    }
    selected = job.number;
    detailsOpen = true;
    shownTaskKey = null;
    paint();
  }

  // Delete Job: a waiting Job only (a running one cannot be deleted, and the back end refuses it too).
  function deleteJob(job) {
    confirmDialog("Delete this Job?", async () => {
      if (await attempt(() => api("DELETE", inWorkspace(currentWorkspace, "jobs", job.number))) !== undefined) { toast("Job deleted"); load(true); }
    }, { detail: "This cannot be undone.", ok: "Delete", tone: "danger" });
  }

  // A Job row inside a Queue lane card: shared 4-column grid [Order] [#] [Title] [Actions].
  // Actions match each lane's role: Running -> Chat; Waiting -> Move/Hold/Delete; On hold -> Return/Delete.
  function jobRow(job, lane, index, count) {
    const isRunning = lane === "running";
    const isQueued = lane === "queued";
    const isOnHold = lane === "on_hold";
    const waiting = !isRunning;
    const mates = laneJobs(lane);
    const row = h("div", {
      class: "jrow" + (selected === job.number ? " selected" : ""),
      "data-job": job.number,
      "data-lane": lane,
      draggable: waiting && mayOrder() ? "true" : "false",
      onclick: (e) => { if (e.target instanceof Element && e.target.closest("button, .drag-handle")) return; select(job); },
    });
    const leadIcon = isRunning
      ? h("span", { class: "jlead" }, h("span", { class: "spin", "data-testid": "queue-job-spinner", "aria-hidden": "true" }))
      : h("span", { class: "drag-handle", "aria-label": "Drag to reorder", title: "Drag to reorder" }, icon("grip"));
    const orderCell = h("span", { class: "q-order-col soft" },
      h("span", { class: "q-order-wrap" },
        leadIcon,
        isQueued ? h("span", { class: "ord", "data-testid": "queue-job-order" }, String(index + 1)) : null));
    const taskCell = h("span", { class: "q-task-col mono soft", "data-testid": "queue-job-task" }, job.task_number != null ? `#${job.task_number}` : "");
    const titleCell = h("span", { class: "q-title-col", "data-testid": "queue-job-title" },
      h("span", { class: "q-title-wrap" },
        h("span", { class: "q-title-text" }, job.task_title)));
    const stop = (fn) => (e) => { e.stopPropagation(); fn(); };
    const holdLabel = isOnHold ? "Move to Waiting" : "Put on hold";
    const actionButtons = isRunning
      ? [
          h("button", {
            type: "button",
            class: "iconbtn small jchat",
            title: "Open Job Chat",
            "aria-label": `Open Job #${job.number} Chat`,
            onclick: stop(() => navigate(queueJobRoute(currentWorkspace, number, job.number, "chat"))),
          }, icon("chat")),
        ]
      : [
          ...(isQueued
            ? [
                iconButton("up", "Move up", stop(() => place(job, mates[index - 1], false)()), { class: "small", disabled: index === 0 || !mayOrder() }),
                iconButton("down", "Move down", stop(() => place(job, mates[index + 1], true)()), { class: "small", disabled: index === count - 1 || !mayOrder() }),
              ]
            : []),
          h("button", {
            type: "button",
            class: "iconbtn small",
            title: holdLabel,
            "aria-label": `${holdLabel} Job #${job.number}`,
            disabled: !mayOrder(),
            onclick: stop(() => setState(job, isOnHold ? "queued" : "on_hold", isOnHold ? "Moved to Waiting" : "Put on hold")()),
          }, icon(isOnHold ? "enter" : "pause")),
          iconButton("trash", `Delete Job #${job.number}`, stop(() => deleteJob(job)), { class: "small danger", disabled: !can("user") }),
        ];
    const actionsCell = h("span", { class: "q-actions-col" }, h("span", { class: "ctl" }, ...actionButtons));
    row.append(orderCell, taskCell, titleCell, actionsCell);
    if (!waiting || !mayOrder()) return row;
    row.addEventListener("dragstart", (e) => { busy = true; row.classList.add("dragging"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(job.number)); });
    row.addEventListener("dragend", () => { row.classList.remove("dragging"); busy = false; });
    row.addEventListener("dragover", (e) => { e.preventDefault(); row.classList.add("drag-over"); });
    row.addEventListener("dragleave", () => row.classList.remove("drag-over"));
    row.addEventListener("drop", async (e) => {  // a Job of this lane is placed before this one; a Job of the other lane joins this lane
      e.preventDefault();
      e.stopPropagation();
      row.classList.remove("drag-over");
      const dragged = waitingJobs().find((j) => j.number === Number(e.dataTransfer.getData("text/plain")));
      busy = false;
      if (!dragged || dragged.number === job.number) return;
      if (dragged.state === job.state) {
        if (job.state === "queued") await place(dragged, job, false)();
      } else {
        await setState(dragged, job.state, job.state === "on_hold" ? "Put on hold" : "Moved to Waiting")();
      }
    });
    return row;
  }

  // Each lane is an independent card so empty Waiting / On hold sections remain clear drop targets.
  function laneCard(lane, title, jobs) {
    const droppable = lane !== "running" && mayOrder();
    const count = jobs.length;
    const empty = lane === "running" ? "No Job is running." : lane === "queued" ? "No waiting Jobs. Add a Task to this Queue from Tasks." : "No Job is on hold. Drag a Job here to hold it.";
    const heading = lane === "running" ? title : `${title} · ${count}`;
    const card = h("section", {
      class: "lane qcard",
      "data-testid": "queue-lane-card",
      "data-lane": lane,
      id: lane === "running" ? "running-section" : `${lane}-lane`,
      "aria-label": title,
    },
    h("div", { class: "qcard-head" }, heading),
    h("div", { class: "qcard-body" },
      ...(count ? jobs.map((job, i) => jobRow(job, lane, i, count))
        : [h("div", { class: "qcard-empty" }, empty)])));
    if (droppable) {
      card.addEventListener("dragover", (e) => { e.preventDefault(); card.classList.add("over"); });
      card.addEventListener("dragleave", (e) => { if (!(e.relatedTarget instanceof Node) || !card.contains(e.relatedTarget)) card.classList.remove("over"); });
      card.addEventListener("drop", async (e) => {
        e.preventDefault();
        card.classList.remove("over");
        const dragged = waitingJobs().find((j) => j.number === Number(e.dataTransfer.getData("text/plain")));
        busy = false;
        if (dragged && dragged.state !== lane) await setState(dragged, lane, lane === "on_hold" ? "Put on hold" : "Moved to Waiting")();
      });
    }
    return card;
  }

  function queueLanes() {
    return h("div", { class: "queue-lanes", role: "region", "aria-label": "Queue jobs" },
      ...LANES.map(([lane, title]) => laneCard(lane, title, laneJobs(lane))));
  }

  const setQueuePreset = (preset) => {
    const nextId = preset ? preset.id : null;
    if (nextId === (data?.queue?.preset?.id ?? null)) return;
    act(() => api("PATCH", inWorkspace(currentWorkspace, "queues", number), { preset_id: nextId }), "Queue Preset updated")();
  };

  const setQueueWorkflow = (workflow) => {
    const nextName = workflow ? workflow.name : null;
    if (nextName === (data?.queue?.workflow?.name ?? null)) return;
    act(() => api("PATCH", inWorkspace(currentWorkspace, "queues", number), { workflow_name: nextName }), "Queue Workflow updated")();
  };

  function queuePresetItems(selectedId) {
    if (presets.length) return presetMenuItems({ presets, selectedId, onPick: setQueuePreset });
    const items = presetMenuItems({ presets, selectedId, onPick: setQueuePreset });
    if (selectedId != null) items.push({ text: "No Preset", dividerBefore: true, current: false, onclick: () => setQueuePreset(null) });
    return items;
  }

  function queueWorkflowItems(selectedName) {
    if (workflows.length) {
      return [
        ...workflows.map((w) => ({ text: w.name, current: w.name === selectedName, onclick: () => setQueueWorkflow(w) })),
        { text: "No Workflow", dividerBefore: true, current: !selectedName, onclick: () => setQueueWorkflow(null) },
      ];
    }
    return [
      { text: "No Workflows yet", disabled: true },
      ...(selectedName ? [{ text: "No Workflow", dividerBefore: true, current: false, onclick: () => setQueueWorkflow(null) }] : []),
    ];
  }

  function footerBar() {
    const q = data.queue;
    const running = q.state === "running";
    const lockConfig = running || !can("user");
    const presetText = q.preset?.name || "Preset";
    const presetTitle = q.preset?.name ? `Preset: ${q.preset.name}` : "No Preset";
    const workflowText = q.workflow?.name || "Workflow";
    const workflowTitle = q.workflow?.name ? `Workflow: ${q.workflow.name}` : "No Workflow";
    const toggled = (btn, itemsFn) => () => {
      if (btn.getAttribute("aria-expanded") === "true") closePopup();
      else openChipMenu(btn, itemsFn());
    };
    const presetBtn = h("button", {
      type: "button",
      id: "queue-preset",
      class: "agent-chip qfoot-chip",
      "aria-label": "Queue Preset",
      title: presetTitle,
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      disabled: lockConfig,
    }, h("span", { class: "agent-chip-label" }, presetText), icon("chevron"));
    presetBtn.addEventListener("click", toggled(presetBtn, () => queuePresetItems(q.preset?.id ?? null)));

    const workflowBtn = h("button", {
      type: "button",
      id: "queue-workflow",
      class: "agent-chip qfoot-chip",
      "aria-label": "Queue Workflow",
      title: workflowTitle,
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      disabled: lockConfig,
    }, h("span", { class: "agent-chip-label" }, workflowText), icon("chevron"));
    workflowBtn.addEventListener("click", toggled(workflowBtn, () => queueWorkflowItems(q.workflow?.name ?? null)));

    return h("div", { class: "qfoot", "data-testid": "queue-footer" },
      h("span", { class: "qfoot-cfg" }, presetBtn, workflowBtn),
      h("span", { class: "qfoot-status", "data-testid": "queue-status" }, ...(() => {
        const askingJob = data.jobs.find((j) => JOB_ASKING.includes(j.state)) || null;
        return queueStatusNodes(q, {
          waiting: Boolean(askingJob),
          onWaitingClick: askingJob ? () => navigate(queueJobRoute(currentWorkspace, number, askingJob.number, "chat")) : null,
        });
      })()),
      h("span", { class: "grow" }),
      can("user") ? h("span", { class: "qbtns" },
        h("button", { type: "button", class: "btn primary", id: "queue-start", disabled: running || !waitingJobs().some((j) => j.state === "queued"), onclick: act(() => api("POST", inWorkspace(currentWorkspace, "queues", number, "/start"), {}), "Queue started") }, "Start"),
        h("button", { type: "button", class: "btn", id: "queue-stop", disabled: !runningJob(), onclick: act(() => api("POST", inWorkspace(currentWorkspace, "queues", number, "/cancel"), {})) }, "Stop")) : null);
  }

  async function paintDetails() {
    if (!view.isConnected) return;
    if (!detailsOpen) {
      shownTaskKey = null;
      setRight({ ariaLabel: "Task details", open: false, crumb: false });
      return;
    }
    if (taskPanel.isEditing()) return;
    const job = data.jobs.find((j) => j.number === selected);
    if (!job || job.task_number == null) {
      shownTaskKey = null;
      setRight({ ariaLabel: "Task details", empty: "Select a Job to see its details.", open: detailsOpen, crumb: false });
      return;
    }
    const mine = selected;
    const stale = () => !view.isConnected || selected !== mine || !detailsOpen || taskPanel.isEditing();
    let task = null;
    try { task = await api("GET", inWorkspace(job.workspace_name, "tasks", job.task_number)); } catch (_) { /* the Task may be gone */ }
    if (stale()) return;
    if (!task) {
      shownTaskKey = null;
      setRight({ ariaLabel: "Task details", empty: "Select a Job to see its details.", open: detailsOpen, crumb: false });
      return;
    }
    const taskKey = `${mine}|${taskFingerprint(task)}`;
    if (taskKey === shownTaskKey) return;
    shownTaskKey = taskKey;
    taskPanel.render(task);
  }

  function paint() {
    stopSticky();
    const footer = footerBar();
    const sentinel = h("div", { class: "qfoot-sentinel", "aria-hidden": "true" });
    main.replaceChildren(h("div", { class: "qv", "data-testid": "queue-view" }, queueLanes(), footer, sentinel));
    if (typeof IntersectionObserver === "function") {
      stickyObserver = new IntersectionObserver((entries) => {
        const entry = entries[0];
        if (entry) footer.classList.toggle("is-stuck", !entry.isIntersecting);
      }, { root: view, threshold: 0 });
      stickyObserver.observe(sentinel);
    }
    paintDetails();
    setRightOpen(detailsOpen);
  }

  const loadGuard = createLatestGuard();
  async function load(force) {
    const token = loadGuard.next();
    let queue;
    let jobs;
    let presetList;
    let workflowList;
    try {
      const active = RUNNING.map((state) => api("GET", `${listPath(currentWorkspace, "jobs")}?queue_number=${encodeURIComponent(number)}&state=${state}&page_size=500`).then((page) => page.items));
      const [info, waitingRes, loadedPresets, loadedWorkflows, ...running] = await Promise.all([
        api("GET", inWorkspace(currentWorkspace, "queues", number)),
        api("GET", inWorkspace(currentWorkspace, "queues", number, "/jobs")),
        loadPresets(),
        listWorkflows(currentWorkspace).catch(() => []),
        ...active,
      ]);
      queue = info;
      jobs = [...running.flat(), ...(waitingRes.items || [])];
      presetList = loadedPresets || [];
      workflowList = loadedWorkflows || [];
    } catch (error) { if (!isAbort(error) && loadGuard.isCurrent(token)) navigate(workspaceUrl("tasks")); return; }
    if (!loadGuard.isCurrent(token) || !view.isConnected) return;
    const presetsKey = presetList.map((p) => `${p.id}:${p.name}`).join(",");
    const workflowsKey = workflowList.map((w) => w.name).join(",");
    const key = `${queueFingerprint(queue)}|${jobs.map(jobFingerprint).join(";")}|${presetsKey}|${workflowsKey}`;
    if (!force && key === last && !busy) {
      if (detailsOpen) paintDetails();
      return;
    }
    if (!force && busy) return;
    last = key;
    presets = presetList;
    workflows = workflowList;
    data = { queue, jobs };
    if (!isEditingInlineTitle()) setCrumb(["Queues", queueNameView()]);
    if (selected !== null && !jobs.some((j) => j.number === selected)) { selected = null; detailsOpen = false; shownTaskKey = null; }
    paint();
  }
  watchNow({ workspace: currentWorkspace, areas: ["queues", "jobs", "tasks", "workflows"] }, () => load(false));
  watch({ workspace: null, areas: ["definitions"] }, () => { invalidatePresetsCache(); load(false); });
}
