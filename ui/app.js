/* AI Factory control screen. Plain JS, no build step. Talks only to this server's /api routes.
   Text from the server is always put in the page with textContent / text nodes, never as markup. */
"use strict";

const STACKS = ["auto", "python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
  "rust-cargo", "ruby-rspec"];
const CODERS = ["aider", "openhands"];
// what a run of each size gets (factory/sizes.py has the numbers)
const SIZES = {
  fix: "A small repair: one feature, 1 hour, and no plan approval. It stops if the work needs more than one feature.",
  standard: "What factory.toml says.",
  large: "Up to 8 features, 6 hours, and a person approves the plan first.",
};
const RUN_BUDGET_S = 10800; // fallback only: a run reports its own deadline (deadline_ts)
const POLL_MS = 2000;
const TAIL_LINES = 50;
const EVENT_PAGE = 200;
const FEATURE_STATUSES = ["pending", "running", "done", "partial", "failed", "skipped"];

const view = document.getElementById("view");
let cleanups = [];
let activeRun = null; // {run_id, pid, started_ts} or null

/* ---------- small helpers */
function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "text") el.textContent = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function runUrl(id, suffix) {
  return "/api/runs/" + encodeURIComponent(id) + (suffix ? "/" + suffix : "");
}

async function api(method, url, body) {
  const options = { method, headers: {}, cache: "no-store" };
  if (method === "POST") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body || {});
  }
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (err) { data = null; }
  return { ok: res.ok, status: res.status, data, text };
}

function errorText(result) {
  if (result.data && typeof result.data.error === "string") return result.data.error;
  return "The server answered " + result.status + ".";
}

function fmtDur(seconds) {
  if (seconds === null || seconds === undefined || isNaN(seconds)) return "-";
  seconds = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(seconds / 3600), mins = Math.floor((seconds % 3600) / 60), secs = seconds % 60;
  if (hrs) return hrs + "h " + String(mins).padStart(2, "0") + "m";
  if (mins) return mins + "m " + String(secs).padStart(2, "0") + "s";
  return secs + "s";
}

function fmtClock(seconds) {
  seconds = Math.max(0, Math.floor(seconds));
  return String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
}

function fmtTime(ts) {
  if (typeof ts !== "number") return "";
  return new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
}

function chip(label, kind) {
  return h("span", { class: "chip " + (kind || label), text: String(label).replace(/_/g, " ") });
}

function alertBox(kind, ...content) {
  return h("div", { class: "alert alert-" + kind, role: kind === "error" ? "alert" : "status" }, ...content);
}

function addCleanup(fn) { cleanups.push(fn); }

function every(fn, ms) {
  const timer = setInterval(fn, ms);
  addCleanup(() => clearInterval(timer));
}

/* ---------- active run pill (top bar) */
async function refreshActive() {
  try {
    const res = await api("GET", "/api/active");
    if (res.ok) activeRun = res.data && res.data.run_id ? res.data : null;
  } catch (err) { /* keep the last known value */ }
  const pill = document.getElementById("active-pill");
  if (activeRun) {
    pill.hidden = false;
    pill.textContent = "Running: " + activeRun.run_id;
    pill.href = "#/run/" + encodeURIComponent(activeRun.run_id);
  } else {
    pill.hidden = true;
  }
  return activeRun;
}

/* ---------- router */
function setNav(name) {
  document.getElementById("nav-new").classList.toggle("active", name === "new");
  document.getElementById("nav-runs").classList.toggle("active", name === "runs");
}

function route() {
  for (const fn of cleanups) fn();
  cleanups = [];
  view.replaceChildren();
  const hash = location.hash.replace(/^#/, "");
  const parts = hash.split("/").filter(Boolean);
  if (parts[0] === "run" && parts[1]) {
    setNav("");
    viewRun(decodeURIComponent(parts[1]));
  } else if (parts[0] === "runs") {
    setNav("runs");
    viewRuns();
  } else {
    setNav("new");
    viewNew();
  }
  window.scrollTo(0, 0);
}

/* ---------- New run */
function field(labelText, control, hint, wide) {
  return h("div", { class: "field" + (wide ? " wide" : "") },
    h("label", { for: control.id, text: labelText }), control, hint ? h("span", { class: "hint", text: hint }) : null);
}

function viewNew() {
  const errorSlot = h("div", { class: "banner" });
  const activeSlot = h("div", { class: "banner" });
  const problem = h("textarea", { id: "f-problem", class: "problem", name: "problem", required: true,
    placeholder: "Paste the problem statement here, or load a .md / .txt file." });
  const picker = h("input", { id: "f-file", type: "file", accept: ".md,.txt,text/markdown,text/plain" });
  picker.addEventListener("change", async () => {
    const file = picker.files && picker.files[0];
    if (!file) return;
    try {
      problem.value = await file.text();
      errorSlot.replaceChildren();
    } catch (err) {
      errorSlot.replaceChildren(alertBox("error", "Could not read that file."));
    }
  });
  const repo = h("input", { id: "f-repo", type: "text", name: "repo", required: true, autocomplete: "off",
    placeholder: "git URL or a local path, e.g. C:\\work\\project" });
  const ref = h("input", { id: "f-ref", type: "text", name: "ref", autocomplete: "off", placeholder: "main (optional)" });
  const stack = h("select", { id: "f-stack", name: "stack" }, STACKS.map((s) => h("option", { value: s, text: s })));
  const testCmd = h("input", { id: "f-test", type: "text", name: "test_cmd", autocomplete: "off",
    placeholder: "optional, e.g. npm test" });
  const coder = h("select", { id: "f-coder", name: "coder" },
    h("option", { value: "", text: "default" }), CODERS.map((c) => h("option", { value: c, text: c })));
  const team = h("input", { id: "f-team", type: "text", name: "team", autocomplete: "off", value: "promptstorm",
    placeholder: "promptstorm" });
  const push = h("input", { id: "f-push", type: "checkbox", name: "push" });
  const merge = h("input", { id: "f-merge", type: "checkbox", name: "merge", disabled: true });
  const deploy = h("input", { id: "f-deploy", type: "checkbox", name: "deploy", disabled: true });
  const noQuestions = h("input", { id: "f-noq", type: "checkbox", name: "no_questions" });
  const approval = h("input", { id: "f-approval", type: "checkbox", name: "approval", checked: true });
  const size = h("select", { id: "f-size", name: "size" }, Object.keys(SIZES).map((s) => h("option", { value: s, text: s })));
  size.value = "standard";
  const sizeField = field("Size", size, SIZES.standard);
  let approvalChoice = null; // what a person ticked in the approval box; null: the box follows the size
  const submit = h("button", { class: "btn btn-cta", type: "submit", text: "Start run" });

  const form = h("form", { class: "card", novalidate: true },
    h("div", { class: "form-grid" },
      field("Problem statement", problem, "The factory turns this into features, tests and commits.", true),
      h("div", { class: "field wide" }, h("label", { for: "f-file", text: "Load from file" }), picker,
        h("span", { class: "hint", text: "A .md or .txt file fills the box above; you can still edit it." })),
      field("Repository", repo, "A git URL or a local path. The factory works on a copy.", true),
      sizeField,
      field("Ref", ref, "Branch, tag or commit to start from."),
      field("Stack", stack, "auto detects it from the repo."),
      field("Test command", testCmd, "Leave empty to use the stack's default."),
      field("Coder", coder),
      field("Team", team, "Shown in the status report."),
      h("label", { class: "check" }, noQuestions,
        h("span", {}, "Skip questions",
          h("small", { text: "The Manager uses its default assumptions instead of asking." }))),
      h("label", { class: "check" }, approval,
        h("span", {}, "Approve the plan before building",
          h("small", { text: "The run shows you its plan and waits. If nobody approves in time it stops, and you can resume it." }))),
      // the delivery chain in one group, in order: each step needs the one before it
      h("fieldset", { class: "options field wide" },
        h("legend", { text: "Delivery" }),
        h("span", { class: "hint", text: "Off by default. Nothing leaves this machine unless you tick Push." }),
        h("div", { class: "check-row" },
          h("label", { class: "check" }, push,
            h("span", {}, "Push the delivery branch",
              h("small", { text: "Pushes factory/<run id> and opens a pull request with the report." }))),
          h("label", { class: "check" }, merge,
            h("span", {}, "Merge when checks pass",
              h("small", { text: "Needs push. Squash-merges only if every gate and the repo's checks pass." }))),
          h("label", { class: "check" }, deploy,
            h("span", {}, "Deploy after merge",
              h("small", { text: "Needs merge. Runs the repo's deploy workflow on the merged code." })))))),
    h("div", { class: "form-actions" }, submit,
      h("span", { class: "hint", text: "One run at a time. The run keeps going if you close this page." })));

  // merge needs push, deploy needs merge: a ticked dependent is cleared when its prerequisite is unticked
  const syncShip = () => {
    if (!push.checked) merge.checked = false;
    if (!merge.checked) deploy.checked = false;
    merge.disabled = !push.checked;
    deploy.disabled = !merge.checked;
  };
  push.addEventListener("change", syncShip);
  merge.addEventListener("change", syncShip);

  const syncApproval = () => {
    Object.assign(approval, approvalBox(size.value, noQuestions.checked, approvalChoice));
    sizeField.querySelector(".hint").textContent = SIZES[size.value];
  };
  approval.addEventListener("change", () => { approvalChoice = approval.checked; });
  noQuestions.addEventListener("change", syncApproval);
  size.addEventListener("change", syncApproval);

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    errorSlot.replaceChildren();
    syncShip();
    const body = { problem: problem.value, repo: repo.value, stack: stack.value, push: push.checked,
      merge: merge.checked, deploy: deploy.checked, no_questions: noQuestions.checked,
      approval: approval.checked, size: size.value };
    for (const [key, el] of [["ref", ref], ["test_cmd", testCmd], ["coder", coder], ["team", team]]) {
      if (el.value.trim()) body[key] = el.value.trim();
    }
    submit.disabled = true;
    submit.textContent = "Starting...";
    try {
      const res = await api("POST", "/api/runs", body);
      if (res.status === 201 && res.data && res.data.run_id) {
        location.hash = "#/run/" + encodeURIComponent(res.data.run_id);
        return;
      }
      const box = alertBox("error",
        h("strong", { text: res.status === 409 ? "A run is already active. " : "Could not start the run. " }), errorText(res));
      if (res.status === 409 && activeRun) {
        box.append(" ", h("a", { href: "#/run/" + encodeURIComponent(activeRun.run_id), text: "Open the active run" }));
      }
      errorSlot.replaceChildren(box);
    } catch (err) {
      errorSlot.replaceChildren(alertBox("error", h("strong", { text: "Could not reach the control server. " }),
        "Check that the control screen is still running."));
    } finally {
      submit.disabled = false;
      submit.textContent = "Start run";
    }
  });

  view.append(
    h("div", { class: "page-head" }, h("div", {}, h("h1", { text: "New run" }),
      h("p", { class: "lede", text: "Paste a problem statement and a repo. The factory builds, tests and commits on its own." }))),
    activeSlot, errorSlot, form);

  refreshActive().then((current) => {
    if (current && activeSlot.isConnected) {
      activeSlot.replaceChildren(alertBox("info", "A run is in progress: ",
        h("a", { href: "#/run/" + encodeURIComponent(current.run_id), text: current.run_id }),
        ". A new run can start when it ends."));
    }
  });
}

/* ---------- Runs list */
function viewRuns() {
  const body = h("div", {});
  view.append(h("div", { class: "page-head" }, h("div", {}, h("h1", { text: "Runs" }),
    h("p", { class: "lede", text: "Newest first. Click a run to open it." })),
    h("a", { class: "btn btn-primary", href: "#/new", text: "New run" })), body);
  let alive = true;
  let shown = null; // what the list currently shows; an unchanged list is not re-rendered, so keyboard focus stays put
  addCleanup(() => { alive = false; });

  async function load() {
    try {
      const [res] = await Promise.all([api("GET", "/api/runs"), refreshActive()]);
      if (!alive) return;
      if (!res.ok || !Array.isArray(res.data)) throw new Error(errorText(res));
      const key = JSON.stringify([res.data, activeRun && activeRun.run_id]);
      if (key === shown) return;
      shown = key;
      body.replaceChildren(res.data.length ? runsTable(res.data) : h("div", { class: "card empty-state" },
        h("h2", { text: "No runs yet" }), h("p", { text: "Start one from the New run page." })));
    } catch (err) {
      if (alive) {
        shown = null; // the warning replaces the table, so the next good poll must render it again
        body.replaceChildren(alertBox("warning", "Could not load the runs list. Retrying..."));
      }
    }
  }
  load();
  every(load, 5000);
}

function runsTable(rows) {
  const open = (id) => { location.hash = "#/run/" + encodeURIComponent(id); };
  const head = h("tr", {}, ["Run", "Verdict", "Features", "Elapsed", "Started"].map((t) => h("th", { text: t })));
  const trs = rows.map((r) => {
    const running = !!(activeRun && activeRun.run_id === r.run_id);
    const verdict = r.verdict || (running ? "running" : "stopped");
    const kind = r.verdict || (running ? "running" : "partial");
    return h("tr", { class: "clickable", onclick: () => open(r.run_id) },
      h("td", {}, h("a", { href: "#/run/" + encodeURIComponent(r.run_id), text: r.run_id })),
      h("td", {}, chip(verdict, kind)),
      h("td", { text: r.features_done + " of " + r.features_total }),
      h("td", { text: fmtDur(r.elapsed_s) }),
      h("td", { text: r.started_ts ? new Date(r.started_ts * 1000).toLocaleString() : "-" }));
  });
  return h("div", { class: "card flush" }, h("table", { class: "runs" }, h("thead", {}, head), h("tbody", {}, trs)));
}

/* ---------- Run view */
function eventFields(e) {
  const parts = [];
  for (const [key, value] of Object.entries(e)) {
    if (key === "ts" || key === "agent" || key === "kind" || key === "run_id") continue;
    let text = typeof value === "string" ? value : JSON.stringify(value);
    text = String(text).replace(/\s+/g, " ");
    if (text.length > 120) text = text.slice(0, 117) + "...";
    parts.push(key + "=" + text);
  }
  const line = parts.join("  ");
  return line.length > 400 ? line.slice(0, 397) + "..." : line;
}

function viewRun(id) {
  const st = {
    run: null, statusMd: null, tail: [], cursor: 0, wait: null, planDeadline: null, failed: false, lastOk: null,
    fetchedAt: 0, firstTry: Date.now(), tailDirty: true, busy: false, confirmTimer: null,
  };
  let alive = true;
  addCleanup(() => { alive = false; clearTimeout(st.confirmTimer); });

  /* skeleton, built once so inputs and buttons keep focus across polls */
  const pausedNote = h("div", { class: "banner", hidden: true });
  const messageSlot = h("div", { class: "banner" });
  const stuckSlot = h("div", { class: "banner" });
  const runIdEl = h("div", { class: "run-id", text: id });
  const chipSlot = h("span", {});
  const elapsedEl = h("b", { text: "-" });
  const budgetEl = h("b", { text: "-" });
  const stopBtn = h("button", { class: "btn btn-ghost", type: "button", text: "Stop", hidden: true });
  const confirmYes = h("button", { class: "btn btn-danger btn-small", type: "button", text: "Yes, stop" });
  const confirmNo = h("button", { class: "btn btn-ghost btn-small", type: "button", text: "Keep running" });
  const confirmBox = h("span", { class: "confirm-box", hidden: true, role: "group", "aria-label": "Confirm stop" },
    "Stop this run?", confirmYes, confirmNo);
  const resumeBtn = h("button", { class: "btn btn-ghost", type: "button", text: "Resume", hidden: true });
  const reportLink = h("a", { class: "btn btn-ghost", text: "Open report", target: "_blank", rel: "noopener",
    "aria-disabled": "true" });

  const stationEl = h("div", { class: "stat-value", text: "-" });
  const stationSub = h("div", { class: "stat-sub", text: "" });
  const testsEl = h("div", { class: "stat-value", text: "-" });
  const commitsEl = h("div", { class: "stat-value", text: "-" });
  const tokensEl = h("div", { class: "stat-value", text: "-" });
  const tokensSub = h("div", { class: "stat-sub", text: "" });

  const statusPre = h("pre", { class: "status-block", text: "Waiting for the first status report..." });
  const humanEl = h("p", { class: "hint", text: "" });
  const deliveryEl = h("div", { class: "hint", "aria-label": "Delivery" });
  const featureList = h("ul", { class: "feature-list" });
  const featureCount = h("span", { class: "hint" });
  const branchCard = h("section", { class: "card", hidden: true });
  const questionsBody = h("div", {});
  const sendBtn = h("button", { class: "btn btn-primary", type: "button", text: "Send answers", hidden: true });
  const questionsMsg = h("div", { class: "hint" });
  const planChip = h("span", {});
  const planCountdown = h("span", { class: "countdown", hidden: true });
  const planText = h("p", { class: "q-text" });
  const planPre = h("pre", { class: "status-block plan", tabindex: "0", "aria-label": "Plan" });
  const planName = h("input", { type: "text", "aria-label": "Your name", autocomplete: "name", maxlength: "80",
    placeholder: "Your name (optional, not checked)" });
  const planNote = h("textarea", { "aria-label": "What to change in the plan",
    placeholder: "To ask for changes, say here what should be different." });
  const approveBtn = h("button", { class: "btn btn-primary", type: "button", text: "Approve" });
  const replanBtn = h("button", { class: "btn btn-secondary", type: "button", text: "Request changes" });
  const planMsg = h("div", { class: "hint", role: "status" });
  const planForm = h("div", { class: "plan-form" }, planName, planNote,
    h("div", { class: "row" }, approveBtn, replanBtn));
  const planCard = h("section", { class: "card plan-card", hidden: true, "aria-label": "Plan approval" },
    h("div", { class: "q-head" }, h("h2", { text: "Plan" }), h("div", { class: "row" }, planCountdown, planChip)),
    planText, planPre, planForm, planMsg);
  const changeInput = h("textarea", { "aria-label": "Change request",
    placeholder: "Paste the change request. The run adds it as new features after the feature it is building now." });
  const changeBtn = h("button", { class: "btn btn-primary", type: "button", text: "Send change" });
  const changeMsg = h("div", { class: "hint" });
  const changeList = h("ul", { class: "feature-list" });
  const tailBody = h("div", { class: "tail-body", tabindex: "0", role: "log", "aria-label": "Event log, newest at the bottom" });
  const tailCount = h("span", { text: "" });

  const wf = workflowPanel(id);
  addCleanup(wf.destroy);

  const tile = (label, valueEl, subEl) =>
    h("div", { class: "stat-card" }, valueEl, h("div", { class: "stat-label", text: label }), subEl);

  view.append(
    h("p", { class: "hint" }, h("a", { href: "#/runs", text: "All runs" })),
    pausedNote, messageSlot,
    h("section", { class: "run-hero" },
      h("div", {}, runIdEl,
        h("div", { class: "meta" }, chipSlot,
          h("div", {}, elapsedEl, "elapsed"), h("div", {}, budgetEl, "budget left"))),
      h("div", { class: "hero-actions" }, stopBtn, confirmBox, resumeBtn, reportLink)),
    stuckSlot, planCard,
    h("section", { class: "tiles", "aria-label": "Run numbers" },
      tile("Station", stationEl, stationSub), tile("Tests passing", testsEl, null),
      tile("Commits", commitsEl, null), tile("Tokens", tokensEl, tokensSub)),
    wf.root,
    h("div", { class: "cols" },
      h("div", { class: "stack" },
        h("section", { class: "card" }, h("h2", { text: "Status report" }), statusPre, humanEl, deliveryEl),
        h("section", { class: "card" }, h("h2", {}, "Features", featureCount), featureList)),
      h("div", { class: "stack" },
        h("section", { class: "card" }, h("h2", { text: "Questions" }), questionsBody,
          h("div", { class: "row" }, sendBtn, questionsMsg)),
        h("section", { class: "card" }, h("h2", { text: "Change request" }), changeList, changeInput,
          h("div", { class: "row" }, changeBtn, changeMsg)),
        branchCard)),
    h("section", { class: "tail", style: "margin-top:20px" },
      h("div", { class: "tail-head" }, h("h2", { text: "Event tail" }), tailCount), tailBody));

  /* stop with an in-page confirm step */
  function resetConfirm() {
    clearTimeout(st.confirmTimer);
    confirmBox.hidden = true;
    render();
  }
  stopBtn.addEventListener("click", () => {
    stopBtn.hidden = true;
    confirmBox.hidden = false;
    confirmNo.focus();
    st.confirmTimer = setTimeout(resetConfirm, 8000);
  });
  confirmNo.addEventListener("click", resetConfirm);
  confirmYes.addEventListener("click", async () => {
    clearTimeout(st.confirmTimer);
    confirmBox.hidden = true;
    try {
      const res = await api("POST", runUrl(id, "stop"), {});
      messageSlot.replaceChildren(res.ok
        ? alertBox("info", res.data && res.data.stopped
          ? "Run stopped. Use Resume to continue from the first unfinished feature." : "The run was not active.")
        : alertBox("error", errorText(res)));
    } catch (err) {
      messageSlot.replaceChildren(alertBox("error", "Could not reach the control server to stop the run."));
    }
    tick();
  });
  resumeBtn.addEventListener("click", async () => {
    resumeBtn.disabled = true;
    try {
      const res = await api("POST", runUrl(id, "resume"), {});
      messageSlot.replaceChildren(res.ok ? alertBox("success", "Resuming the run...") : alertBox("error", errorText(res)));
    } catch (err) {
      messageSlot.replaceChildren(alertBox("error", "Could not reach the control server to resume the run."));
    }
    tick();
  });
  reportLink.addEventListener("click", (ev) => {
    if (reportLink.getAttribute("aria-disabled") === "true") ev.preventDefault();
  });

  /* questions: one card per question, kept between polls so typed answers survive */
  const qCards = new Map();
  const NO_QUESTIONS = "\0no-questions"; // cannot equal an ids.join() of real question ids
  let shownQuestions = null; // ids of the cards currently in the panel; the panel is only re-ordered when they change
  function qCard(qid) {
    let card = qCards.get(qid);
    if (card) return card;
    card = {
      root: h("div", { class: "q-item" }),
      badge: h("span", {}),
      countdown: h("span", { class: "countdown", hidden: true }),
      text: h("p", { class: "q-text" }),
      def: h("p", { class: "q-default" }),
      answered: h("p", { class: "q-answered", hidden: true }),
      input: h("textarea", { "aria-label": "Answer to " + qid, placeholder: "Your answer (optional if the default is fine)",
        hidden: true }),
    };
    card.root.append(h("div", { class: "q-head" }, h("span", {}, h("strong", { text: qid + " " }), card.badge), card.countdown),
      card.text, card.def, card.answered, card.input);
    qCards.set(qid, card);
    return card;
  }

  function renderQuestions() {
    const run = st.run || {};
    const asked = Array.isArray(run.questions) ? run.questions.filter((q) => q && typeof q.id === "string") : [];
    const answers = run.answers && typeof run.answers === "object" ? run.answers : {};
    const openIds = st.wait ? st.wait.ids : [];
    const ids = asked.map((q) => q.id);
    for (const oid of openIds) if (!ids.includes(oid)) ids.push(oid);
    if (!ids.length) {
      if (shownQuestions !== NO_QUESTIONS) {
        questionsBody.replaceChildren(h("p", { class: "empty", text: "The Manager has not asked any questions." }));
        shownQuestions = NO_QUESTIONS;
      }
      sendBtn.hidden = true;
      return;
    }
    const nodes = [];
    let anyOpen = false;
    for (const qid of ids) {
      const q = asked.find((x) => x.id === qid) || {};
      const card = qCard(qid);
      const answered = qid in answers;
      const isOpen = openIds.includes(qid) && !answered;
      anyOpen = anyOpen || isOpen;
      card.root.className = "q-item" + (isOpen ? " open" : "");
      card.text.textContent = q.question || "(question text not available yet)";
      card.def.replaceChildren(h("b", { text: "If unanswered: " }), q.default_assumption || "-");
      card.badge.replaceChildren(answered ? chip("answered", "done")
        : (isOpen ? chip("waiting", "running") : chip("default used", "pending")));
      card.countdown.hidden = !isOpen;
      card.input.hidden = !isOpen;
      card.answered.hidden = !answered;
      if (answered) card.answered.textContent = "Answer: " + answers[qid];
      nodes.push(card.root);
    }
    const order = ids.join("\n");
    if (order !== shownQuestions) { // re-attaching a card would drop focus from a textarea being typed in
      questionsBody.replaceChildren(...nodes);
      shownQuestions = order;
    }
    sendBtn.hidden = !anyOpen;
    updateCountdowns();
  }

  /* the plan waiting for approval. A decision carries the digest of the plan on this page, so the server refuses it
     when a newer plan has replaced the one that was read. */
  let shownPlan = null;
  function renderPlan() {
    const req = st.run ? st.run.approval : null;
    const state = approvalState(req, !!(activeRun && activeRun.run_id === id));
    planCard.hidden = !state;
    if (!state) return;
    if (req.digest !== shownPlan) { // only then: re-writing it every poll would drop a selection in it
      shownPlan = req.digest;
      planPre.textContent = req.spec || "(the plan's text is not available; see spec.md in the run folder)";
    }
    planChip.replaceChildren(chip(state.label, state.chip));
    planText.textContent = state.text;
    planForm.hidden = !state.open;
    updateCountdowns();
  }

  async function decide(action) {
    const note = planNote.value.trim();
    if (action === "change" && !note) {
      planMsg.textContent = "Say what to change first.";
      planNote.focus();
      return;
    }
    approveBtn.disabled = replanBtn.disabled = true;
    try {
      const res = await api("POST", runUrl(id, "approval"),
        { digest: shownPlan, action, note, by: planName.value.trim() });
      planMsg.textContent = res.ok ? "" : errorText(res);
      if (res.ok) planNote.value = "";
    } catch (err) {
      planMsg.textContent = "Could not reach the control server. Your text is still here; try again.";
    }
    approveBtn.disabled = replanBtn.disabled = false;
    tick();
  }
  approveBtn.addEventListener("click", () => decide("approve"));
  replanBtn.addEventListener("click", () => decide("change"));

  function updateCountdowns() {
    const planLeft = typeof st.planDeadline === "number" ? st.planDeadline - Date.now() / 1000 : null;
    planCountdown.hidden = planLeft === null || planForm.hidden || !(activeRun && activeRun.run_id === id);
    if (!planCountdown.hidden) {
      planCountdown.textContent = planLeft > 0 ? fmtClock(planLeft) + " left" : "time is up";
      planCountdown.classList.toggle("late", planLeft <= 0);
    }
    if (!st.wait) return;
    const left = typeof st.wait.deadline === "number" ? st.wait.deadline - Date.now() / 1000 : null;
    for (const card of qCards.values()) {
      if (card.countdown.hidden) continue;
      if (left === null) { card.countdown.textContent = "waiting"; continue; }
      card.countdown.textContent = left > 0 ? fmtClock(left) + " left" : "using defaults";
      card.countdown.classList.toggle("late", left <= 0);
    }
  }

  sendBtn.addEventListener("click", async () => {
    const body = {};
    for (const [qid, card] of qCards) {
      if (!card.input.hidden && card.input.value.trim()) body[qid] = card.input.value.trim();
    }
    if (!Object.keys(body).length) {
      questionsMsg.textContent = "Type an answer first.";
      return;
    }
    sendBtn.disabled = true;
    try {
      const res = await api("POST", runUrl(id, "answers"), body);
      questionsMsg.textContent = res.ok ? "Saved. The run picks answers up within a couple of seconds." : errorText(res);
    } catch (err) {
      questionsMsg.textContent = "Could not reach the control server. Your text is still here; try again.";
    }
    sendBtn.disabled = false;
    tick();
  });

  changeBtn.addEventListener("click", async () => {
    const text = changeInput.value.trim();
    if (!text) {
      changeMsg.textContent = "Type or paste the change first.";
      return;
    }
    changeBtn.disabled = true;
    try {
      const res = await api("POST", runUrl(id, "change"), { text });
      if (res.ok) {
        changeInput.value = "";
        changeMsg.textContent = res.data && res.data.running
          ? "Queued. The Manager plans it as soon as the current feature ends."
          : "Saved, but this run is not going: press Resume to build it.";
      } else {
        changeMsg.textContent = errorText(res);
      }
    } catch (err) {
      changeMsg.textContent = "Could not reach the control server. Your text is still here; try again.";
    }
    changeBtn.disabled = false;
    tick();
  });

  const CHANGE_CHIP = { waiting: "pending", planned: "done", failed: "failed" };
  function renderChanges(changes) {
    const items = Array.isArray(changes) ? changes : [];
    changeList.replaceChildren(...items.map((c) => h("li", {},
      chip(c.state === "waiting" ? "waiting" : c.state, CHANGE_CHIP[c.state] || "pending"),
      h("span", { class: "ftitle", text: c.first_line || c.name }))));
  }

  /* rendering */
  function liveElapsed() {
    const run = st.run;
    if (!run || typeof run.elapsed_s !== "number") return null;
    const running = !run.verdict && activeRun && activeRun.run_id === id && !st.failed;
    // elapsed_s is frozen when status.json is written (every few minutes): count on from that moment
    const since = typeof run.status_ts === "number" ? Date.now() / 1000 - run.status_ts
      : (Date.now() - st.fetchedAt) / 1000;
    return run.elapsed_s + (running ? Math.max(0, since) : 0);
  }

  function renderHeader() {
    const run = st.run;
    let label, kind;
    if (!run) { label = "starting"; kind = "starting"; }
    else if (run.verdict) { label = run.verdict; kind = run.verdict; }
    else if (activeRun && activeRun.run_id === id) { label = "running"; kind = "running"; }
    else { label = "stopped"; kind = "partial"; }
    chipSlot.replaceChildren(chip(label, kind));
    const elapsed = liveElapsed();
    elapsedEl.textContent = elapsed === null ? "-" : fmtDur(elapsed);
    // the run logs its own deadline (from run_budget_s); older runs fall back to the default
    const left = run && run.verdict ? null
      : run && typeof run.deadline_ts === "number" ? run.deadline_ts - Date.now() / 1000
      : elapsed === null ? null : RUN_BUDGET_S - elapsed;
    budgetEl.textContent = left === null ? "-" : fmtDur(Math.max(0, left));

    const mine = !!(activeRun && activeRun.run_id === id);
    stopBtn.hidden = !mine || !confirmBox.hidden;
    if (!mine) confirmBox.hidden = true;
    resumeBtn.hidden = !run || mine || run.verdict === "full_green";
    resumeBtn.disabled = !!activeRun && !mine;
    resumeBtn.title = activeRun && !mine ? "Another run is active" : "Continue from the first unfinished feature";
    const reportReady = !!(run && run.verdict);
    reportLink.setAttribute("aria-disabled", reportReady ? "false" : "true");
    if (reportReady) reportLink.setAttribute("href", runUrl(id, "report.md"));
    else reportLink.removeAttribute("href");
  }

  async function copyText(text, button) {
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; } catch (err) { ok = false; }
    if (!ok) {
      const tmp = h("textarea", { readonly: true, style: "position:fixed;opacity:0" });
      tmp.value = text;
      document.body.append(tmp);
      tmp.select();
      try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
      tmp.remove();
    }
    button.textContent = ok ? "Copied" : "Copy failed";
    setTimeout(() => { button.textContent = "Copy"; }, 1800);
  }

  function renderBody() {
    const run = st.run;
    if (!run) {
      const waited = (Date.now() - st.firstTry) / 1000;
      statusPre.textContent = waited < 60
        ? "Starting... the run folder appears a few seconds after the run process starts."
        : "Still no run folder after a minute. The run may have failed before it started; check the console log in the runs folder.";
      stuckSlot.replaceChildren();
      return;
    }
    stationEl.textContent = run.station ? run.station.charAt(0).toUpperCase() + run.station.slice(1) : "-";
    stationSub.textContent = run.task_total
      ? "Task " + (run.task_index || 0) + " of " + run.task_total + (run.task_title ? " - " + run.task_title : "") : "";
    testsEl.textContent = typeof run.tests_total === "number" ? run.tests_passed + " / " + run.tests_total : "not run yet";
    commitsEl.textContent = run.commits === null || run.commits === undefined ? "-" : String(run.commits);
    tokensEl.textContent = typeof run.tokens === "number" ? run.tokens.toLocaleString() : "-";
    tokensSub.textContent = typeof run.cost_usd === "number"
      ? "$" + run.cost_usd.toFixed(2) + " - " + (run.llm_calls || 0) + " model calls" : "";

    humanEl.textContent = humanInputText(run.human_input);
    deliveryEl.replaceChildren(...deliveryNodes(run.delivery));
    renderChanges(run.changes);
    // replaceChildren(null) would print the text "null": pass nothing instead
    stuckSlot.replaceChildren(...(run.stuck_on && run.stuck_on !== "nothing"
      ? [alertBox("warning", h("strong", { text: "Stuck on: " }), run.stuck_on)] : []));
    if (st.statusMd !== null) statusPre.textContent = st.statusMd;

    const features = Array.isArray(run.features) ? run.features : [];
    featureCount.textContent = features.length
      ? "  " + features.filter((f) => f.status === "done").length + " of " + features.length + " done" : "";
    featureList.replaceChildren(...(features.length ? features.map((f) => {
      const known = FEATURE_STATUSES.includes(f.status), note = featureNote(f);
      return h("li", { class: f.status === "running" ? "current" : "" },
        h("span", { class: "fid", text: f.id }),
        h("span", { class: "ftitle", text: f.title || "(untitled)" }, note ? h("span", { class: "fneeds", text: note }) : null),
        chip(known ? f.status : String(f.status), known ? f.status : "pending"));
    }) : [h("li", {}, h("span", { class: "empty", text: "The Manager has not planned features yet." }))]));

    if (run.delivery_branch && branchCard.hidden) {
      const copy = h("button", { class: "btn btn-secondary btn-small", type: "button", text: "Copy" });
      copy.addEventListener("click", () => copyText(run.delivery_branch, copy));
      branchCard.append(h("h2", { text: "Delivery branch" }),
        h("div", { class: "branch" }, h("code", { text: run.delivery_branch }), copy));
      branchCard.hidden = false;
    }
    renderPlan();
    renderQuestions();
  }

  function renderTail() {
    if (!st.tailDirty) return;
    st.tailDirty = false;
    const atBottom = tailBody.scrollHeight - tailBody.scrollTop - tailBody.clientHeight < 40;
    tailBody.replaceChildren(...(st.tail.length ? st.tail.map((e) => {
      const kind = String(e.kind || "");
      const bad = /error|fail|crash|rate_limit/i.test(kind) || !!e.error;
      return h("div", { class: "ev" + (bad ? " bad" : "") },
        h("span", { class: "t", text: fmtTime(e.ts) }), h("span", { class: "a", text: String(e.agent || "") }),
        h("span", { class: "k", text: kind }), h("span", { class: "f", text: eventFields(e) }));
    }) : [h("div", { class: "ev" }, h("span", { class: "f", text: "No events yet." }))]));
    tailCount.textContent = "last " + st.tail.length + " events, newest at the bottom";
    if (atBottom) tailBody.scrollTop = tailBody.scrollHeight;
  }

  function renderPaused() {
    pausedNote.hidden = !st.failed;
    if (st.failed) {
      pausedNote.replaceChildren(alertBox("warning", h("strong", { text: "Updates paused. " }),
        "Cannot reach the control server" + (st.lastOk ? " (last update " + st.lastOk.toLocaleTimeString() + ")" : "") +
        ". The run itself keeps going; this page retries every 2 seconds."));
    }
  }

  function render() {
    renderPaused();
    renderHeader();
    renderBody();
    renderTail();
  }

  /* polling */
  function ingest(events) {
    for (const e of events) {
      st.tail.push(e);
      if (st.tail.length > TAIL_LINES) st.tail.shift();
      if (e.kind === "questions_wait") st.wait = { ids: Array.isArray(e.ids) ? e.ids : [], deadline: e.deadline_ts };
      else if (["questions_done", "run_end", "run_start", "run_resume"].includes(e.kind)) st.wait = null;
      if (e.kind === "approval_wait") st.planDeadline = e.deadline_ts;
      else if (["approval_done", "run_end", "run_start", "run_resume"].includes(e.kind)) st.planDeadline = null;
    }
    if (events.length) st.tailDirty = true;
  }

  async function pullEvents() {
    for (let page = 0; page < 40; page++) {
      const res = await api("GET", runUrl(id, "events?after=" + st.cursor));
      if (!res.ok || !res.data || !Array.isArray(res.data.events)) return res;
      ingest(res.data.events);
      st.cursor = res.data.next;
      if (res.data.events.length < EVENT_PAGE) return res;
    }
    return { ok: true, status: 200 };
  }

  async function tick() {
    if (!alive || st.busy) return;
    st.busy = true;
    try {
      const results = await Promise.allSettled([api("GET", runUrl(id)), api("GET", runUrl(id, "status.md")),
        pullEvents(), refreshActive(), wf.pull()]);
      if (!alive) return;
      const [runRes, mdRes, evRes] = results;
      st.failed = !(runRes.status === "fulfilled" && runRes.value.status < 500);
      if (runRes.status === "fulfilled" && runRes.value.ok && runRes.value.data) {
        st.run = runRes.value.data;
        st.fetchedAt = Date.now();
        st.lastOk = new Date();
      } else if (runRes.status === "fulfilled" && runRes.value.status === 404) {
        st.lastOk = new Date(); // not there yet: the run is still starting
      }
      if (mdRes.status === "fulfilled" && mdRes.value.ok) st.statusMd = mdRes.value.text;
      if (evRes.status === "fulfilled" && evRes.value.status >= 500) st.failed = true;
      render();
    } finally {
      st.busy = false;
    }
  }

  render();
  wf.start();
  tick();
  every(tick, POLL_MS);
  every(() => { if (st.run) { renderHeader(); updateCountdowns(); } }, 1000);
}


/* The approval box on the New run page; what it shows is what is sent. A person's own tick (choice) wins; otherwise a
   fix goes without approval and the other sizes ask for it. Skipping questions says nobody is there, so it clears the
   box, except for a large run: its approval only goes off by hand, and until then the server refuses that start. */
function approvalBox(size, skipQuestions, choice) {
  if (skipQuestions && size !== "large") return { checked: false, disabled: true };
  return { checked: choice ?? size !== "fix", disabled: false };
}

/* What the plan card says: { open: a decision is possible, label, chip, text }, or null when no plan was posted. */
function approvalState(req, running) {
  if (!req || !req.digest) return null;
  const resume = running ? "" : " Press Resume to go on.";
  if (req.state === "open" && !req.decision) {
    return running
      ? { open: true, label: "waiting", chip: "running", text: "Read the plan. Nothing is built until you approve it." }
      : { open: true, label: "waiting", chip: "partial",
        text: "The run stopped and nothing was built from this plan. Decide here, then press Resume." };
  }
  const action = req.state === "open" ? req.decision.action : req.state;
  if (action === "approve") return { open: false, label: "approved", chip: "done", text: "This plan is approved." + (req.state === "open" ? resume : "") };
  if (action === "change") return { open: false, label: "changes asked for", chip: "pending", text: "The Manager plans again with your note." + resume };
  return { open: false, label: "not approved", chip: "failed", text: "Nobody approved this plan in time, so it was not built." };
}

/* Under a feature's title: the features it needs, or why it was skipped. */
function featureNote(f) {
  if (f.status === "skipped" && f.reason) return f.reason;
  return Array.isArray(f.needs) && f.needs.length ? "needs " + f.needs.join(", ") : "";
}

function humanInputText(info) {
  if (!info) return "";
  const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
  const answered = info.answered || [], resumes = info.resumes || 0, defaulted = info.defaulted || 0;
  const done = [];
  if (answered.length) done.push(plural(answered.length, "question") + " answered (" + answered.join(", ") + ")");
  if (resumes) done.push(plural(resumes, "resume"));
  if (info.decisions) done.push(plural(info.decisions, "decision") + " on plans");
  let text = done.length ? done.join(", ") : (defaulted ? "no answers or resumes" : "none");
  if (defaulted) text += "; " + plural(defaulted, "question") + " used " + (defaulted === 1 ? "its" : "their") + " default assumption";
  return "Human input: " + text;
}

/* The delivery end of a run (build check, pull request, checks, merge, deploy); mirrors delivery_lines in reporter.py.
   Each line is { text, url?, alt?, suffix? }; an https url is shown as a link after the text. */
function deliveryLines(info) {
  if (!info) return [];
  const { build, pr, pr_review: review, checks, merge, deploy } = info;
  const lines = [];
  if (!build) lines.push({ text: "Build: not run" });
  else if (build.status === "not_checked" || !build.status) lines.push({ text: "Build: not checked" });
  else lines.push({ text: "Build: " + build.status + " (" + (build.cmd || []).join(" ") + ")" });
  if (!pr) lines.push({ text: "PR: none" });
  else if (pr.skipped) lines.push({ text: "PR: skipped (" + (pr.reason || "no reason given") + ")" });
  else if (pr.ok) lines.push({ text: "PR:", url: pr.url || "", alt: "#" + pr.number, suffix: pr.draft ? " (draft)" : "" });
  else lines.push({ text: "PR: failed (" + (pr.error || "unknown error") + ")" });
  if (!review) lines.push({ text: "Review comment: not posted" });
  else lines.push({ text: review.ok ? "Review comment: posted" : "Review comment: failed (" + (review.error || "") + ")" });
  if (!checks) lines.push({ text: "Checks: not checked" });
  else {
    const failed = checks.failed || [];
    lines.push({ text: "Checks: " + (checks.result || "unknown") + (checks.result === "failed" && failed.length ? " (" + failed.join(", ") + ")" : "") });
  }
  if (!merge) lines.push({ text: "Merge: off" });
  else if (merge.ok) lines.push({ text: ("Merge: merged " + String(merge.sha || "").slice(0, 7)).trim() });
  else lines.push({ text: "Merge: not merged: " + ((merge.blocked && merge.blocked.length ? merge.blocked.join("; ") : "") || merge.reason || merge.error || merge.conclusion || "unknown reason") });
  if (!deploy) lines.push({ text: "Deploy: off" });
  else if (deploy.ok) lines.push({ text: "Deploy: success", url: deploy.url || "" });
  else lines.push({ text: "Deploy: failed: " + (deploy.reason || deploy.error || deploy.conclusion || "unknown reason") });
  return lines;
}

function safeLink(url, label) {
  try {
    if (new URL(url).protocol !== "https:") return null;
  } catch (err) { return null; }
  return h("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: label || url });
}

function deliveryNodes(info) {
  if (!info || !Object.values(info).some((step) => step)) return [];  // nothing delivered yet: show nothing
  return deliveryLines(info).map((line) => {
    const target = line.url ? (safeLink(line.url) || line.url) : line.alt;
    return h("div", {}, line.text, target ? " " : "", target || "", line.suffix || "");
  });
}

/* ---------- Workflow panel: the run as a graph (FlowGraph from flow.js), with metrics, health and an inspector.
   Data comes from GET /api/runs/<id>/workflow; it is only fetched while the panel is open. */
const WF_STATUS = ["idle", "pending", "running", "completed", "failed"];
const WF_TABS = [["overview", "Overview"], ["logs", "Logs"], ["input", "Input"], ["output", "Output"],
  ["errors", "Errors"], ["deps", "Dependencies"]];

const wfStore = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem("factory.wf." + key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (err) { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem("factory.wf." + key, JSON.stringify(value)); } catch (err) { /* private mode */ }
  },
};

function wfValue(value) {
  if (value === null || value === undefined || value === "") return "-";
  if (typeof value === "string" && /^https:\/\//.test(value)) return safeLink(value) || value;
  if (typeof value === "object") {
    return Object.entries(value).map(([k, v]) => k + " " + (typeof v === "object" && v !== null ? JSON.stringify(v) : v)).join(", ");
  }
  return String(value);
}

function wfKv(obj) {
  const entries = Object.entries(obj || {}).filter(([, v]) => v !== null && v !== undefined && v !== "");
  if (!entries.length) return h("p", { class: "none", text: "Nothing recorded." });
  return h("dl", { class: "wf-kv" }, entries.flatMap(([k, v]) => [h("dt", { text: k.replace(/_/g, " ") }), h("dd", {}, wfValue(v))]));
}

function workflowPanel(runId) {
  const prefersDark = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const st = {
    open: wfStore.get("open", true), theme: wfStore.get("theme", prefersDark ? "dark" : "light"),
    follow: wfStore.get("follow", false), feature: "", data: null, shown: null, selected: null, tab: "overview",
    inspShown: null, featKey: null, busy: false, failed: false,
  };

  const btn = (text, label, onclick, extra) =>
    h("button", Object.assign({ class: "wf-btn", type: "button", text, "aria-label": label, title: label, onclick }, extra || {}));
  const featSel = h("select", { "aria-label": "Feature shown in the loop" });
  const openBtn = btn("", "", () => setOpen(!st.open));
  const zoomLabel = h("span", { class: "wf-zoom", text: "100%", "aria-live": "off" });
  const followBtn = btn("Follow", "Follow the running stage", () => {
    st.follow = !st.follow;
    wfStore.set("follow", st.follow);
    graph.setFollow(st.follow);
    followBtn.setAttribute("aria-pressed", String(st.follow));
    if (st.follow && st.data && st.data.current) graph.centerOn(st.data.current, false);
  }, { "aria-pressed": String(st.follow) });
  const themeBtn = btn("Dark", "Dark theme", () => setTheme(st.theme === "dark" ? "light" : "dark"));
  const fullBtn = btn("Fullscreen", "Fullscreen", () => toggleFullscreen(), { "aria-pressed": "false" });
  const metricsEl = h("div", { class: "wf-metrics", "aria-label": "Run metrics" });
  const healthEl = h("div", { class: "wf-health", "aria-label": "Health" });
  const canvas = h("div", { "aria-label": "Workflow graph. Arrow keys pan, plus and minus zoom, 0 fits." });
  const inspector = h("aside", { class: "wf-inspector", "aria-label": "Stage details" });
  const legend = h("div", { class: "wf-legend", "aria-label": "Legend" },
    WF_STATUS.map((s) => h("span", {}, h("i", { class: s }), s)),
    h("span", {}, h("i", { class: "dashed" }), "optional step"),
    h("span", {}, h("i", { class: "background" }), "background (blinks when it sends)"));
  const body = h("div", { class: "wf-body" },
    h("div", { class: "wf-toolbar", role: "toolbar", "aria-label": "Graph controls" },
      btn("−", "Zoom out", () => graph.zoomBy(1 / 1.2)), zoomLabel, btn("+", "Zoom in", () => graph.zoomBy(1.2)),
      btn("Fit", "Fit to view", () => graph.fit()), h("span", { class: "sep" }),
      btn("Expand all", "Expand all groups", () => { graph.setAllGroups(false); saveCollapsed(); }),
      btn("Collapse all", "Collapse all groups", () => { graph.setAllGroups(true); saveCollapsed(); }),
      h("span", { class: "sep" }), followBtn, themeBtn, fullBtn,
      h("span", { class: "hint", text: "Drag to pan · Ctrl + scroll to zoom · click a stage for details" })),
    metricsEl, healthEl,
    h("div", { class: "wf-main" }, canvas, inspector), legend);
  const root = h("section", { class: "wf-card", "data-theme": st.theme, "aria-label": "Workflow" },
    h("div", { class: "wf-head" }, h("h2", { text: "Workflow" }),
      h("span", { class: "wf-subtitle", text: "One run: tests first, code until green, then deliver" }), featSel, openBtn),
    body);

  const graph = new window.FlowGraph(canvas, {
    follow: st.follow, collapsed: wfStore.get("collapsed", []),
    onSelect: (nodeId) => { st.selected = nodeId; renderInspector(true); },
    onToggle: saveCollapsed,
    onZoom: (k) => { zoomLabel.textContent = Math.round(k * 100) + "%"; },
  });

  function saveCollapsed() { wfStore.set("collapsed", [...graph.collapsed]); }

  function setTheme(theme) {
    st.theme = theme;
    wfStore.set("theme", theme);
    root.setAttribute("data-theme", theme);
    themeBtn.setAttribute("aria-pressed", String(theme === "dark"));
  }

  function setOpen(open) {
    st.open = open;
    wfStore.set("open", open);
    body.hidden = !open;
    openBtn.textContent = open ? "Hide" : "Show";
    openBtn.setAttribute("aria-expanded", String(open));
    openBtn.setAttribute("aria-label", open ? "Hide the workflow" : "Show the workflow");
    if (open) pull(true).then(() => graph.fit());
  }

  /* fullscreen: the browser's on the whole card (inspector included), else a fixed overlay */
  const isFull = () => document.fullscreenElement === root || root.classList.contains("wf-max");
  function fullChanged() {
    const full = isFull();
    fullBtn.setAttribute("aria-pressed", String(full));
    fullBtn.textContent = full ? "Exit fullscreen" : "Fullscreen";
    graph.opts.wheelZoom = full;  // fullscreen has no page to scroll: the wheel zooms
    requestAnimationFrame(() => graph.fit());
  }
  function toggleFullscreen() {
    if (document.fullscreenElement === root) { document.exitFullscreen(); return; }
    if (root.classList.contains("wf-max")) { root.classList.remove("wf-max"); fullChanged(); return; }
    const overlay = () => { root.classList.add("wf-max"); fullChanged(); };
    if (root.requestFullscreen) root.requestFullscreen().catch(overlay); else overlay();
  }
  const onEsc = (ev) => { if (ev.key === "Escape" && root.classList.contains("wf-max")) { root.classList.remove("wf-max"); fullChanged(); } };
  document.addEventListener("fullscreenchange", fullChanged);
  document.addEventListener("keydown", onEsc);

  featSel.addEventListener("change", () => {
    st.feature = featSel.value;
    pull(true);
  });

  /* data */
  async function pull(force) {
    if (!st.open || (st.busy && !force)) return null;
    st.busy = true;
    try {
      const res = await api("GET", runUrl(runId, "workflow" + (st.feature ? "?feature=" + encodeURIComponent(st.feature) : "")));
      if (res.ok && res.data && Array.isArray(res.data.nodes)) {
        st.failed = false;
        if (res.text !== st.shown) {  // an unchanged graph is not re-rendered
          st.shown = res.text;
          st.data = res.data;
          render();
        }
      } else if (res.status !== 404) {
        st.failed = true;
        renderHealth();
      }
      return res;
    } catch (err) {
      st.failed = true;
      renderHealth();
      return null;
    } finally {
      st.busy = false;
    }
  }

  function render() {
    const data = st.data;
    const groups = (data.groups || []).map((g) => {
      const m = g.meta || {};
      const parts = [];
      if (m.feature) parts.push(m.feature + " · " + m.index + " of " + m.total + (m.title ? " · " + m.title : ""));
      if (m.attempts && m.attempts > 1) parts.push("attempt " + m.attempts);
      let text = parts.join(" · ");
      if (text.length > 70) text = text.slice(0, 69) + "…";
      return Object.assign({}, g, { metaText: text });
    });
    graph.update(Object.assign({}, data, { groups }));
    if (st.selected) graph.select(st.selected);
    renderFeatures();
    renderMetrics();
    renderHealth();
    renderInspector(false);
  }

  function renderFeatures() {
    const data = st.data;
    const key = JSON.stringify([data.features, data.running_feature, st.feature]);
    if (key === st.featKey) return;  // rebuilding the options would close an open dropdown
    st.featKey = key;
    const current = h("option", { value: "", text: "Current feature" + (data.feature && !st.feature ? " (" + data.feature + ")" : "") });
    featSel.replaceChildren(current, ...(data.features || []).map((f) => h("option", { value: f.id,
      text: f.id + " · " + (f.title || "untitled") + " — " + String(f.status).replace(/_/g, " ") })));
    featSel.value = st.feature;
    featSel.hidden = !(data.features || []).length;
  }

  function renderMetrics() {
    const m = st.data.metrics || {};
    const num = (v) => (typeof v === "number" ? v.toLocaleString() : "-");
    const items = [
      ["Elapsed", m.elapsed_s === null || m.elapsed_s === undefined ? "-" : fmtDur(m.elapsed_s)],
      ["Features", m.features_total ? (m.features_done || 0) + " / " + m.features_total : "-"],
      ["Tests", typeof m.tests_total === "number" ? m.tests_passed + " / " + m.tests_total : "not run"],
      ["LLM calls", num(m.llm_calls)],
      ["Tokens", num(m.tokens)],
      ["Cost", typeof m.cost_usd === "number" ? "$" + m.cost_usd.toFixed(2) : "-"],
      ["Errors", num(m.errors)],
    ];
    metricsEl.replaceChildren(...items.map(([label, value]) => h("div", { class: "wf-metric" }, h("b", { text: value }), h("span", { text: label }))));
  }

  function renderHealth() {
    const hl = (st.data && st.data.health) || {};
    const chips = [];
    const chipEl = (kind, text, title) => h("span", { class: "hchip " + kind, text, title: title || text });
    if (st.failed) chips.push(chipEl("bad", "Workflow data unavailable, retrying"));
    if (st.data) {
      chips.push(chipEl(hl.process === "running" ? "ok" : "", "Process " + (hl.process || "unknown")));
      if (hl.heartbeat === "none") chips.push(chipEl("", "No events yet"));
      else chips.push(chipEl(hl.heartbeat === "stale" ? "warn" : "ok", "Last event " + fmtDur(hl.last_event_s) + " ago",
        hl.heartbeat === "stale" ? "No event for over two minutes" : "Heartbeat"));
      if (hl.llm_error_rate === null || hl.llm_error_rate === undefined) chips.push(chipEl("", "LLM: no calls in 5 min"));
      else chips.push(chipEl(hl.llm_error_rate > 0.2 ? "bad" : hl.llm_error_rate > 0 ? "warn" : "ok",
        "LLM errors " + Math.round(hl.llm_error_rate * 100) + "% of " + hl.llm_recent_calls + " calls"));
      if (typeof hl.disk_free_gb === "number") {
        chips.push(chipEl(hl.disk_free_pct < 10 ? "bad" : hl.disk_free_pct < 20 ? "warn" : "ok",
          "Disk " + hl.disk_free_gb + " GB free"));
      }
      if (typeof hl.server_uptime_s === "number") chips.push(chipEl("ok", "Server up " + fmtDur(hl.server_uptime_s)));
    }
    healthEl.replaceChildren(h("span", { class: "label", text: "Health" }), ...chips);
  }

  function labelOf(nodeId) {
    const data = st.data || {};
    const node = (data.nodes || []).find((n) => n.id === nodeId);
    if (node) return node.label;
    const group = (data.groups || []).find((g) => "group:" + g.id === nodeId);
    return group ? group.label : nodeId;
  }

  function selectNode(nodeId) {
    if (nodeId.startsWith("group:")) { graph.toggleGroup(nodeId.slice(6), false); return; }
    st.selected = nodeId;
    graph.select(nodeId);
    graph.centerOn(nodeId, true);
    renderInspector(true);
  }

  function renderInspector(force) {
    const node = st.selected && st.data ? (st.data.nodes || []).find((n) => n.id === st.selected) : null;
    if (!node) {
      if (st.inspShown !== "") {
        inspector.replaceChildren(h("p", { class: "empty", text: "Select a stage to see its status, timing, logs, inputs, outputs, errors and dependencies." }));
        st.inspShown = "";
      }
      return;
    }
    const key = JSON.stringify(node) + st.tab;
    if (!force && key === st.inspShown) return;
    st.inspShown = key;
    // the panel is rebuilt while a stage runs: keep keyboard focus and scroll where they were
    const focusKey = document.activeElement && inspector.contains(document.activeElement)
      ? document.activeElement.getAttribute("data-fk") : null;
    const oldPane = inspector.querySelector(".wf-pane");
    const scroll = oldPane ? oldPane.scrollTop : 0;

    const status = WF_STATUS.includes(node.status) ? node.status : "idle";
    const close = h("button", { class: "wf-btn", type: "button", text: "×", "aria-label": "Close details", "data-fk": "close",
      onclick: () => { st.selected = null; graph.select(null); renderInspector(true); } });
    const head = h("div", { class: "wf-insp-head" },
      h("div", {}, h("h3", { text: node.label }), h("p", { text: node.sub || "" }),
        h("span", { class: "wf-status " + status, text: status })), close);
    const tabs = h("div", { class: "wf-tabs", role: "tablist", "aria-label": "Stage details" }, WF_TABS.map(([tid, label]) => {
      const count = tid === "logs" ? (node.logs || []).length : tid === "errors" ? (node.errors || []).length : 0;
      return h("button", { class: "wf-tab", type: "button", role: "tab", "aria-selected": String(st.tab === tid), "data-fk": "tab-" + tid,
        onclick: () => { st.tab = tid; renderInspector(true); } }, label,
      count && tid === "errors" ? h("span", { class: "count", text: String(count) }) : (count ? " " + count : ""));
    }));
    const pane = h("div", { class: "wf-pane", role: "tabpanel", tabindex: "0" }, ...inspectorPane(node));
    inspector.replaceChildren(head, tabs, pane);
    pane.scrollTop = scroll;
    if (focusKey) {
      const again = [...inspector.querySelectorAll("[data-fk]")].find((el) => el.getAttribute("data-fk") === focusKey);
      if (again) again.focus();
    }
  }

  function inspectorPane(node) {
    if (st.tab === "logs") {
      const logs = node.logs || [];
      if (!logs.length) return [h("p", { class: "none", text: "No events for this stage yet." })];
      return [h("div", { class: "wf-log", role: "log" }, logs.slice().reverse().map((e) => {
        const bad = /error|fail|crash|rate_limit/i.test(e.kind) || !!(e.fields && e.fields.error);
        return h("div", { class: "row" + (bad ? " bad" : "") }, h("span", { class: "t", text: fmtTime(e.ts) }),
          h("span", { class: "k", text: e.kind + (e.agent ? "  · " + e.agent : "") }),
          h("span", { class: "f", text: eventFields(e.fields || {}) }));
      }))];
    }
    if (st.tab === "input") return [wfKv(node.inputs)];
    if (st.tab === "output") return [wfKv(node.outputs)];
    if (st.tab === "errors") {
      const errors = node.errors || [];
      return errors.length ? [h("ul", { class: "wf-errors" }, errors.map((t) => h("li", { text: t })))]
        : [h("p", { class: "none", text: "No errors." })];
    }
    if (st.tab === "deps") {
      const depButtons = (ids) => ids.length ? h("div", { class: "wf-deps" }, ids.map((d) => h("button", { class: "wf-btn", type: "button",
        text: labelOf(d), "data-fk": "dep-" + d, onclick: () => selectNode(d) }))) : h("p", { class: "none", text: "None." });
      const deps = node.deps || {};
      const services = deps.services || [];
      return [h("h4", { text: "Upstream" }), depButtons(deps.upstream || []),
        h("h4", { text: "Downstream" }), depButtons(deps.downstream || []),
        h("h4", { text: "Services" }),
        services.length ? services.flatMap((sv) => [h("p", {}, h("strong", { text: sv.label })), wfKv(sv.metrics)])
          : h("p", { class: "none", text: "No external services used." })];
    }
    const overview = {
      status: node.status + (node.note ? " (" + node.note + ")" : ""),
      started: node.started_ts ? fmtTime(node.started_ts) : null,
      ended: node.ended_ts && node.status !== "running" ? fmtTime(node.ended_ts) : null,
      processing_time: typeof node.duration_s === "number" ? fmtDur(node.duration_s) : null,
      attempts: node.attempts || null,
      group: node.group ? labelOf("group:" + node.group) : null,
    };
    const out = [wfKv(overview), h("h4", { text: "Metrics" }), wfKv(node.metrics)];
    if (node.id === "trail") {
      out.push(h("h4", { text: "Activity" }), wfKv({
        last_sent: node.last_sent_ts ? fmtTime(node.last_sent_ts) + " (" + (node.note || "") + ")" : "nothing sent yet",
        how: "blinks for a few seconds each time status.md is written or a status is pushed; every send is in Logs" }));
      out.push(h("h4", { text: "Files" }), h("div", { class: "wf-deps" },
        h("a", { class: "wf-btn", href: runUrl(runId, "status.md"), target: "_blank", rel: "noopener", text: "status.md" }),
        h("a", { class: "wf-btn", href: runUrl(runId, "report.md"), target: "_blank", rel: "noopener", text: "report.md" })));
    }
    return out;
  }

  return {
    root,
    pull: () => pull(false),
    start() {
      setTheme(st.theme);
      setOpen(st.open);
      renderInspector(true);
    },
    destroy() {
      document.removeEventListener("fullscreenchange", fullChanged);
      document.removeEventListener("keydown", onEsc);
      if (document.fullscreenElement === root) document.exitFullscreen().catch(() => {});
      graph.destroy();
    },
  };
}

/* ---------- start: last, so every top-level const above is initialised before the first route */
window.addEventListener("hashchange", route);
route();
refreshActive();
setInterval(refreshActive, 5000);
