/* Coditas Factory control screen. Plain JS, no build step. Talks only to this server's /api routes.
   Text from the server is always put in the page with textContent / text nodes, never as markup. */
"use strict";

const STACKS = ["auto", "python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
  "rust-cargo", "ruby-rspec"];
const CODERS = ["aider", "openhands"];
const RUN_BUDGET_S = 10800; // fallback only: a run reports its own deadline (deadline_ts)
const POLL_MS = 2000;
const TAIL_LINES = 50;
const EVENT_PAGE = 200;
const FEATURE_STATUSES = ["pending", "running", "done", "partial", "failed"];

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
  const team = h("input", { id: "f-team", type: "text", name: "team", autocomplete: "off", placeholder: "Team name (optional)" });
  const push = h("input", { id: "f-push", type: "checkbox", name: "push" });
  const merge = h("input", { id: "f-merge", type: "checkbox", name: "merge", disabled: true });
  const deploy = h("input", { id: "f-deploy", type: "checkbox", name: "deploy", disabled: true });
  const noQuestions = h("input", { id: "f-noq", type: "checkbox", name: "no_questions" });
  const submit = h("button", { class: "btn btn-cta", type: "submit", text: "Start run" });

  const form = h("form", { class: "card", novalidate: true },
    h("div", { class: "form-grid" },
      field("Problem statement", problem, "The factory turns this into features, tests and commits.", true),
      h("div", { class: "field wide" }, h("label", { for: "f-file", text: "Load from file" }), picker,
        h("span", { class: "hint", text: "A .md or .txt file fills the box above; you can still edit it." })),
      field("Repository", repo, "A git URL or a local path. The factory works on a copy.", true),
      field("Ref", ref, "Branch, tag or commit to start from."),
      field("Stack", stack, "auto detects it from the repo."),
      field("Test command", testCmd, "Leave empty to use the stack's default."),
      field("Coder", coder),
      field("Team", team, "Shown in the status report."),
      h("label", { class: "check" }, noQuestions,
        h("span", {}, "Skip questions",
          h("small", { text: "The Manager uses its default assumptions instead of asking." }))),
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

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    errorSlot.replaceChildren();
    syncShip();
    const body = { problem: problem.value, repo: repo.value, stack: stack.value, push: push.checked,
      merge: merge.checked, deploy: deploy.checked, no_questions: noQuestions.checked };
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
    run: null, statusMd: null, tail: [], cursor: 0, wait: null, failed: false, lastOk: null,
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
  const changeInput = h("textarea", { "aria-label": "Change request",
    placeholder: "Paste the change request. The run adds it as new features after the feature it is building now." });
  const changeBtn = h("button", { class: "btn btn-primary", type: "button", text: "Send change" });
  const changeMsg = h("div", { class: "hint" });
  const changeList = h("ul", { class: "feature-list" });
  const tailBody = h("div", { class: "tail-body", tabindex: "0", role: "log", "aria-label": "Event log, newest at the bottom" });
  const tailCount = h("span", { text: "" });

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
    stuckSlot,
    h("section", { class: "tiles", "aria-label": "Run numbers" },
      tile("Station", stationEl, stationSub), tile("Tests passing", testsEl, null),
      tile("Commits", commitsEl, null), tile("Tokens", tokensEl, tokensSub)),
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

  function updateCountdowns() {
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
    // the run logs its own deadline (run_budget_s, or stop_at when that is sooner); older runs fall back to the default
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
      const known = FEATURE_STATUSES.includes(f.status);
      return h("li", { class: f.status === "running" ? "current" : "" },
        h("span", { class: "fid", text: f.id }), h("span", { class: "ftitle", text: f.title || "(untitled)" }),
        chip(known ? f.status : String(f.status), known ? f.status : "pending"));
    }) : [h("li", {}, h("span", { class: "empty", text: "The Manager has not planned features yet." }))]));

    if (run.delivery_branch && branchCard.hidden) {
      const copy = h("button", { class: "btn btn-secondary btn-small", type: "button", text: "Copy" });
      copy.addEventListener("click", () => copyText(run.delivery_branch, copy));
      branchCard.append(h("h2", { text: "Delivery branch" }),
        h("div", { class: "branch" }, h("code", { text: run.delivery_branch }), copy));
      branchCard.hidden = false;
    }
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
        pullEvents(), refreshActive()]);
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
  tick();
  every(tick, POLL_MS);
  every(() => { if (st.run) { renderHeader(); updateCountdowns(); } }, 1000);
}

/* ---------- start */
window.addEventListener("hashchange", route);
route();
refreshActive();
setInterval(refreshActive, 5000);

function humanInputText(info) {
  if (!info) return "";
  const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
  const answered = info.answered || [], resumes = info.resumes || 0, defaulted = info.defaulted || 0;
  const done = [];
  if (answered.length) done.push(plural(answered.length, "question") + " answered (" + answered.join(", ") + ")");
  if (resumes) done.push(plural(resumes, "resume"));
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
