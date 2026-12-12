"""A local stand-in for the buildathon's Factory Floor server: `uv run factory floor-mock`.

`POST /v1/events` follows the reporting guide's rules:
- 401: the Bearer token is missing or wrong.
- 400: the body is broken, with a `problems` list (not JSON or over 32 KB; a missing or unknown `type`; `stages`
  outside 1-20 unique names of at most 30 characters; a `stage` not among the stages, case ignored; a `status` that
  is not one of the four; `now` over 200 characters; more than 5 links).
- 429: over 30 messages a minute.
- 202: accepted. Fields left out keep their last value, and the reply shows the team's stage, status and stages.

The first `done` sets the finish time, and a later `status: working` clears it. A team silent for 3 minutes is
STALLED. `GET /` is a live page of every team's tile and the messages received; `GET /api/state` is the same as
JSON. Everything is kept in memory.
"""

import json
import threading
import time
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

EVENT_PATH = "/v1/events"
MAX_BODY = 32 * 1024
RATE_LIMIT, RATE_WINDOW_S = 30, 60.0
STALL_S = 180.0
TYPES = ("heartbeat", "pipeline", "stage_change", "human_intervention", "artifact", "done")
STATUSES = ("working", "blocked", "waiting_on_human", "done")
MAX_STAGES, MAX_STAGE_CHARS, MAX_NOW, MAX_LINKS = 20, 30, 200, 5
LOG_KEEP = 200
FIELDS = ("stages", "stage", "status", "now", "message", "progress", "tests", "agents_active", "human_interventions",
          "links", "usage")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate(event: Any, known_stages: list[str]) -> list[str]:
    """The problems with one event, given the stages the team sent before; empty when it is fine."""
    if not isinstance(event, dict):
        return ["the body must be a JSON object"]
    problems: list[str] = []
    kind = event.get("type")
    if kind is None:
        problems.append("type is required")
    elif kind not in TYPES:
        problems.append(f"type must be one of {', '.join(TYPES)}")
    stages = known_stages
    if "stages" in event:
        new = event["stages"]
        if not isinstance(new, list) or not all(isinstance(n, str) and n.strip() for n in new):
            problems.append("stages must be a list of names")
        else:
            if not 1 <= len(new) <= MAX_STAGES:
                problems.append(f"stages must have 1 to {MAX_STAGES} names")
            if any(len(n) > MAX_STAGE_CHARS for n in new):
                problems.append(f"each stage name must be at most {MAX_STAGE_CHARS} characters")
            if len({n.lower() for n in new}) != len(new):
                problems.append("stages must not repeat")
            stages = new
    if "stage" in event:
        stage = event["stage"]
        if not isinstance(stage, str):
            problems.append("stage must be a string")
        elif not stages:
            problems.append("send your stages before a stage")
        elif stage.lower() not in {s.lower() for s in stages}:
            problems.append(f'stage "{stage}" is not in your stages')
    if "status" in event and event["status"] not in STATUSES:
        problems.append(f"status must be one of {', '.join(STATUSES)}")
    if "now" in event and (not isinstance(event["now"], str) or len(event["now"]) > MAX_NOW):
        problems.append(f"now must be a string of at most {MAX_NOW} characters")
    if "message" in event and not isinstance(event["message"], str):
        problems.append("message must be a string")
    if "links" in event:
        links = event["links"]
        if not isinstance(links, dict) or not all(isinstance(v, str) for v in links.values()):
            problems.append("links must be an object of URLs")
        elif len(links) > MAX_LINKS:
            problems.append(f"at most {MAX_LINKS} links")
    for name, keys in (("progress", ("done", "total")), ("tests", ("passed", "failed"))):
        if name in event:
            value = event[name]
            if not isinstance(value, dict) or not all(_is_int(value.get(k, 0)) for k in keys):
                problems.append(f"{name} must be {{{', '.join(keys)}}} with whole numbers")
    for name in ("agents_active", "human_interventions"):
        if name in event and not _is_int(event[name]):
            problems.append(f"{name} must be a whole number")
    if "usage" in event:
        usage = event["usage"]
        if not isinstance(usage, dict) or not isinstance(usage.get("by_model", []), list):
            problems.append("usage must be an object with a by_model list")
    return problems


class FloorState:
    """Every team's tile and the recent messages; thread-safe."""

    def __init__(self, tokens: dict[str, str], clock: Callable[[], float] = time.time):
        self.tokens = dict(tokens)  # token -> team
        self.clock = clock
        self.lock = threading.Lock()
        self.teams: dict[str, dict] = {}
        self.recent: dict[str, deque] = {}
        self.log: deque[dict] = deque(maxlen=LOG_KEEP)

    def receive(self, auth: str | None, raw: bytes) -> tuple[int, dict]:
        now = self.clock()
        token = (auth or "").removeprefix("Bearer ").strip() if (auth or "").startswith("Bearer ") else ""
        team = self.tokens.get(token)
        with self.lock:
            if team is None:
                return self._answer(now, "?", 401, None, {"ok": False, "problems": ["token missing or wrong"]})
            window = self.recent.setdefault(team, deque())
            while window and window[0] <= now - RATE_WINDOW_S:
                window.popleft()
            window.append(now)
            if len(window) > RATE_LIMIT:
                return self._answer(now, team, 429, None,
                                    {"ok": False, "problems": [f"over {RATE_LIMIT} messages a minute"]})
            if len(raw) > MAX_BODY:
                return self._answer(now, team, 400, None, {"ok": False, "problems": ["body is over 32 KB"]})
            try:
                event = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return self._answer(now, team, 400, None, {"ok": False, "problems": ["body is not JSON"]})
            tile = self.teams.setdefault(team, self._new_tile(team, now))
            problems = validate(event, tile["stages"])
            if problems:
                return self._answer(now, team, 400, event, {"ok": False, "problems": problems})
            self._apply(tile, event, now)
            reply = {"ok": True, "stage": tile["stage"], "status": tile["status"], "stages": tile["stages"]}
            return self._answer(now, team, 202, event, reply)

    @staticmethod
    def _new_tile(team: str, now: float) -> dict:
        return {"team": team, "stages": [], "stage": None, "status": None, "now": "", "message": "",
                "progress": None, "tests": None, "agents_active": None, "human_interventions": None, "links": {},
                "usage": None, "first_seen": now, "last_seen": now, "finished_at": None, "messages": 0,
                "last_type": None}

    def _apply(self, tile: dict, event: dict, now: float) -> None:
        for name in FIELDS:
            if name in event:
                tile[name] = event[name]
        if "stage" in event:  # the team's own spelling of the stage
            tile["stage"] = next(s for s in tile["stages"] if s.lower() == event["stage"].lower())
        if event["type"] == "done":
            tile["status"] = "done"
            if tile["finished_at"] is None:
                tile["finished_at"] = now
        elif event.get("status") == "working":
            tile["finished_at"] = None
        tile["last_seen"] = now
        tile["messages"] += 1
        tile["last_type"] = event["type"]

    def _answer(self, now: float, team: str, code: int, event: Any, reply: dict) -> tuple[int, dict]:
        self.log.appendleft({"ts": now, "team": team, "code": code,
                             "type": event.get("type") if isinstance(event, dict) else None,
                             "body": event, "problems": reply.get("problems", [])})
        return code, reply

    def snapshot(self) -> dict:
        now = self.clock()
        with self.lock:
            teams = [dict(t) for t in self.teams.values()]
            log = list(self.log)[:100]
        finished = sorted((t for t in teams if t["finished_at"] is not None), key=lambda t: t["finished_at"])
        for place, t in enumerate(finished, 1):
            t["place"] = place
        for t in teams:
            t["silent_s"] = round(now - t["last_seen"], 1)
            t["stalled"] = t["finished_at"] is None and now - t["last_seen"] >= STALL_S
            t.setdefault("place", None)
        return {"server_time": now, "stall_s": STALL_S, "teams": teams, "log": log}


def make_handler(state: FloorState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data, default=str).encode("utf-8"), "application/json")

        def do_POST(self) -> None:
            if self.path.split("?")[0] != EVENT_PATH:
                self._json(404, {"ok": False, "problems": [f"POST to {EVENT_PATH}"]})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(min(length, MAX_BODY + 1)) if length > 0 else b""
            code, reply = state.receive(self.headers.get("Authorization"), raw)
            self._json(code, reply)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(200, state.snapshot())
            else:
                self._json(404, {"ok": False})

        def log_message(self, *args) -> None:  # the page shows the messages; keep the console quiet
            pass

    return Handler


def make_server(host: str, port: int, tokens: dict[str, str],
                clock: Callable[[], float] = time.time) -> ThreadingHTTPServer:
    state = FloorState(tokens, clock)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.floor = state  # type: ignore[attr-defined]
    return server


def parse_tokens(values: list[str] | None, default_team: str = "PromptStorm") -> dict[str, str]:
    """`["team=token", "token"]` -> {token: team}; a bare token belongs to `default_team`."""
    out: dict[str, str] = {}
    for value in values or ["dev-token"]:
        team, sep, token = value.partition("=")
        if not sep:
            team, token = default_team, value
        out[token.strip()] = team.strip() or default_team
    return out


def serve(host: str, port: int, tokens: dict[str, str]) -> int:
    server = make_server(host, port, tokens)
    shown = "127.0.0.1" if host in ("0.0.0.0", "") else host
    print(f"Factory Floor mock on http://{shown}:{port}/  (events: http://{shown}:{port}{EVENT_PATH})", flush=True)
    for token, team in tokens.items():
        print(f"  team {team}: put in .env\n    FACTORY_FLOOR_URL=http://{shown}:{port}{EVENT_PATH}\n"
              f"    FACTORY_FLOOR_TOKEN={token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Factory Floor (mock)</title>
<style>
  :root { --bg:#0f0d17; --card:#1a1726; --line:#2c2840; --text:#eeeaf8; --mute:#9a94b3;
          --working:#13a8c4; --waiting:#7b3cf0; --blocked:#f0245a; --done:#22a35a; --violet:#9900e6; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
  header { display:flex; align-items:baseline; gap:16px; padding:18px 28px; border-bottom:1px solid var(--line); }
  header h1 { margin:0; font-size:22px; letter-spacing:.2px; }
  header .sub { color:var(--mute); }
  header .clock { margin-left:auto; color:var(--mute); font-variant-numeric:tabular-nums; }
  main { padding:22px 28px; display:grid; gap:26px; }
  .tiles { display:grid; grid-template-columns:repeat(auto-fill, minmax(440px, 1fr)); gap:18px; }
  .empty { color:var(--mute); padding:28px; border:1px dashed var(--line); border-radius:12px; }
  .tile { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px 20px; display:grid; gap:12px; }
  .tile.stalled { border-color:var(--blocked); box-shadow:0 0 0 1px var(--blocked) inset; }
  .row { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .team { font-size:20px; font-weight:650; }
  .badge { font-size:11px; font-weight:700; letter-spacing:.6px; padding:3px 8px; border-radius:99px; text-transform:uppercase; }
  .badge.live { background:var(--done); color:#fff; }
  .badge.stalled { background:var(--blocked); color:#fff; }
  .badge.place { background:var(--violet); color:#fff; }
  .status { display:inline-flex; align-items:center; gap:6px; color:var(--mute); }
  .dot { width:10px; height:10px; border-radius:50%; background:var(--mute); }
  .dot.working { background:var(--working); } .dot.waiting_on_human { background:var(--waiting); }
  .dot.blocked { background:var(--blocked); } .dot.done { background:var(--done); }
  .stage { font-size:17px; font-weight:600; }
  .stage small { color:var(--mute); font-weight:500; margin-left:4px; }
  .now { color:var(--text); min-height:1.4em; }
  .chips { display:flex; flex-wrap:wrap; gap:5px; }
  .chip { font-size:11px; padding:2px 7px; border-radius:6px; border:1px solid var(--line); color:var(--mute); }
  .chip.past { color:var(--text); border-color:#3d3858; }
  .chip.cur { background:var(--violet); border-color:var(--violet); color:#fff; }
  .bar { height:8px; background:#2a2638; border-radius:99px; overflow:hidden; }
  .bar > span { display:block; height:100%; background:linear-gradient(90deg, var(--violet), var(--working)); }
  .stats { display:grid; grid-template-columns:repeat(4, 1fr); gap:8px; }
  .stat { background:#14121e; border-radius:8px; padding:8px 10px; }
  .stat b { display:block; font-size:16px; font-variant-numeric:tabular-nums; }
  .stat span { color:var(--mute); font-size:11px; }
  .pass { color:var(--done); } .fail { color:var(--blocked); }
  table { width:100%; border-collapse:collapse; font-size:12.5px; }
  th, td { text-align:left; padding:5px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
  th { color:var(--mute); font-weight:600; }
  td.num { font-variant-numeric:tabular-nums; }
  .models td, .models th { padding:3px 6px; font-size:12px; }
  .links a { color:#c9a6ff; margin-right:10px; }
  .meta { color:var(--mute); font-size:12px; }
  h2 { margin:0 0 8px; font-size:15px; color:var(--mute); font-weight:600; }
  .code { font-weight:700; } .c2 { color:var(--done); } .c4 { color:var(--blocked); }
  details summary { cursor:pointer; color:var(--mute); }
  pre { margin:6px 0 0; white-space:pre-wrap; word-break:break-word; font-size:11.5px; color:#cfc8e6; }
</style>
</head>
<body>
<header><h1>Factory Floor</h1><span class="sub">local mock receiver</span><span class="clock" id="clock"></span></header>
<main>
  <section class="tiles" id="tiles"><div class="empty">No messages yet. Point FACTORY_FLOOR_URL at this server's /v1/events.</div></section>
  <section><h2>Messages received (newest first)</h2>
    <table><thead><tr><th>Time</th><th>Team</th><th>Code</th><th>Type</th><th>Details</th></tr></thead><tbody id="log"></tbody></table>
  </section>
</main>
<script>
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmtTime = ts => new Date(ts * 1000).toLocaleTimeString();
const num = n => n == null ? "–" : Number(n).toLocaleString();
const ago = s => s < 60 ? `${Math.round(s)}s ago` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s ago`;

function tile(t) {
  const stages = t.stages || [];
  const idx = stages.findIndex(s => s.toLowerCase() === String(t.stage || "").toLowerCase());
  const chips = stages.map((s, i) => `<span class="chip ${i === idx ? "cur" : i < idx ? "past" : ""}">${esc(s)}</span>`).join("");
  const p = t.progress, tests = t.tests, u = t.usage;
  const pct = p && p.total ? Math.min(100, Math.round(100 * p.done / p.total)) : 0;
  const status = t.stalled ? "stalled" : (t.status || "unknown");
  const badges = [
    t.links && t.links.deploy ? `<span class="badge live">Live</span>` : "",
    t.stalled ? `<span class="badge stalled">Stalled</span>` : "",
    t.place ? `<span class="badge place">#${t.place} · ${fmtTime(t.finished_at)}</span>` : "",
  ].join("");
  const models = u && u.by_model && u.by_model.length ? `<table class="models"><thead><tr><th>Model</th><th>In</th><th>Out</th><th>Cache read</th><th>Cost</th></tr></thead><tbody>${
    u.by_model.map(m => `<tr><td>${esc(m.model)}</td><td class="num">${num(m.input_tokens)}</td><td class="num">${num(m.output_tokens)}</td><td class="num">${num(m.cache_read_tokens)}</td><td class="num">${m.cost_usd == null ? "–" : "$" + Number(m.cost_usd).toFixed(2)}</td></tr>`).join("")
  }</tbody></table>` : "";
  const links = Object.entries(t.links || {}).map(([k, v]) => `<a href="${esc(v)}" target="_blank" rel="noopener">${esc(k)}</a>`).join("");
  return `<article class="tile ${t.stalled ? "stalled" : ""}">
    <div class="row"><span class="team">${esc(t.team)}</span>${badges}
      <span class="status" style="margin-left:auto"><span class="dot ${esc(t.stalled ? "blocked" : t.status)}"></span>${esc(status)}</span></div>
    <div class="stage">${esc(t.stage || "no stage yet")}${idx >= 0 ? `<small>${idx + 1}/${stages.length}</small>` : ""}</div>
    <div class="now">${esc(t.now || "")}</div>
    ${chips ? `<div class="chips">${chips}</div>` : ""}
    ${p ? `<div><div class="bar"><span style="width:${pct}%"></span></div><div class="meta">${num(p.done)} of ${num(p.total)} tasks</div></div>` : ""}
    <div class="stats">
      <div class="stat"><b>${tests ? `<span class="pass">${num(tests.passed)}</span> / <span class="fail">${num(tests.failed)}</span>` : "–"}</b><span>tests passed / failed</span></div>
      <div class="stat"><b>${num(t.agents_active)}</b><span>agents active</span></div>
      <div class="stat"><b>${num(t.human_interventions)}</b><span>human interventions</span></div>
      <div class="stat"><b>${num(u && u.llm_calls)}</b><span>LLM calls</span></div>
    </div>
    ${models}
    ${t.message ? `<div class="meta">Last message: ${esc(t.message)}</div>` : ""}
    <div class="row meta"><span class="links">${links}</span><span style="margin-left:auto">${t.messages} msgs · last ${esc(t.last_type || "")} ${ago(t.silent_s)}</span></div>
  </article>`;
}

function logRow(m) {
  const detail = m.problems && m.problems.length ? `<span class="fail">${esc(m.problems.join("; "))}</span>`
    : esc((m.body && (m.body.now || m.body.message || (m.body.stages || []).join(" → "))) || "");
  const key = `${m.ts}|${m.team}|${m.code}`;
  const body = m.body ? `<details data-k="${esc(key)}" ${openBodies.has(key) ? "open" : ""}><summary>body</summary><pre>${esc(JSON.stringify(m.body, null, 2))}</pre></details>` : "";
  return `<tr><td class="num">${fmtTime(m.ts)}</td><td>${esc(m.team)}</td><td class="code ${m.code < 300 ? "c2" : "c4"}">${m.code}</td><td>${esc(m.type || "")}</td><td>${detail}${body}</td></tr>`;
}

const openBodies = new Set();  // message bodies a person expanded stay open across refreshes
async function refresh() {
  try {
    const r = await fetch("/api/state", {cache: "no-store"});
    const s = await r.json();
    document.getElementById("clock").textContent = new Date(s.server_time * 1000).toLocaleTimeString();
    const tiles = document.getElementById("tiles");
    tiles.innerHTML = s.teams.length ? s.teams.map(tile).join("")
      : `<div class="empty">No messages yet. Point FACTORY_FLOOR_URL at this server's /v1/events.</div>`;
    const log = document.getElementById("log");
    openBodies.clear();
    log.querySelectorAll("details[open]").forEach(d => openBodies.add(d.dataset.k));
    log.innerHTML = s.log.map(logRow).join("");
  } catch (e) {
    document.getElementById("clock").textContent = "server not reachable";
  }
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""
