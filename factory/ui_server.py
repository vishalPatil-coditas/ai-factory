"""Control screen server: static pages from `ui/`, a JSON API over the runs folder, and the job manager.

A run is a subprocess of the factory CLI. `runs_root/active.json` records `{run_id, pid, started_ts}`, so the
server can be restarted without losing track of a run and a run survives a closed browser. Argv lists only;
nothing here uses a shell.
"""

import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from factory.approval import StaleDecision, read_request, save_decision
from factory.changes import list_changes, submit_change
from factory.coders.base import child_env
from factory.config import Settings
from factory.events import RunLog
from factory.fsutil import write_atomic
from factory.sizes import SIZES
from factory.stacks import BUILTIN
from factory.workflow import build_workflow

ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"

MAX_BODY = 256 * 1024
REQUEST_TIMEOUT_S = 30  # a client that stalls mid-request cannot hold a handler thread forever
MAX_PROBLEM = 200_000
MAX_REPO = 500
MAX_REF = 200
MAX_TEAM = 100
EVENTS_PAGE = 200
CODERS = ("aider", "openhands")
RUN_ID = re.compile(r"[\w.-]+")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/flow.js": ("flow.js", "text/javascript; charset=utf-8"),
    "/flow.css": ("flow.css", "text/css; charset=utf-8"),
    "/logo.png": ("logo.png", "image/png"),
    "/promptstorm-logo.png": ("promptstorm-logo.png", "image/png"),
}


class Busy(Exception):
    """A run is already active."""


@dataclass
class StartRequest:
    problem: str
    repo: str
    ref: str | None = None
    stack: str = "auto"
    test_cmd: str | None = None
    coder: str | None = None
    push: bool = False
    team: str | None = None
    no_questions: bool = False
    merge: bool = False
    deploy: bool = False
    approval: bool | None = None  # None: what the size or factory.toml says
    size: str | None = None  # None: what factory.toml says


def _one_line(name: str, value, limit: int, *, required: bool = False) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{name} is required")
        return None
    if "\n" in value or "\r" in value or "\0" in value:
        raise ValueError(f"{name} must be a single line")
    if len(value) > limit:
        raise ValueError(f"{name} is longer than {limit} characters")
    if value.startswith("-"):
        raise ValueError(f"{name} must not start with '-'")
    return value


def validate(req: StartRequest) -> StartRequest:
    """Return a cleaned copy of `req`, or raise ValueError naming the first bad field."""
    if not isinstance(req.problem, str) or not req.problem.strip():
        raise ValueError("problem is required")
    if len(req.problem) > MAX_PROBLEM:
        raise ValueError(f"problem is longer than {MAX_PROBLEM} characters")
    repo = _one_line("repo", req.repo, MAX_REPO, required=True)
    ref = _one_line("ref", req.ref, MAX_REF)
    team = _one_line("team", req.team, MAX_TEAM)
    if not isinstance(req.stack, str) or not (req.stack == "auto" or req.stack in BUILTIN):
        raise ValueError(f"unknown stack {req.stack!r}; use auto or one of: {', '.join(BUILTIN)}")
    if req.coder is not None and req.coder not in CODERS:
        raise ValueError(f"coder must be one of: {', '.join(CODERS)}")
    test_cmd = None
    if req.test_cmd is not None:
        if not isinstance(req.test_cmd, str):
            raise ValueError("test_cmd must be a string")
        if req.test_cmd.strip():
            test_cmd = req.test_cmd.strip()
            if "\n" in test_cmd or "\r" in test_cmd or len(test_cmd) > MAX_REPO:
                raise ValueError("test_cmd must be a single line of at most 500 characters")
            try:
                shlex.split(test_cmd)
            except ValueError as exc:
                raise ValueError(f"test_cmd is not valid: {exc}") from None
    for name in ("push", "no_questions", "merge", "deploy"):
        if not isinstance(getattr(req, name), bool):
            raise ValueError(f"{name} must be true or false")
    if req.approval is not None and not isinstance(req.approval, bool):
        raise ValueError("approval must be true or false")
    if req.size is not None and (not isinstance(req.size, str) or req.size not in SIZES):
        raise ValueError(f"size must be one of: {', '.join(SIZES)}")
    by_size = SIZES[req.size or "standard"].get("approval") == "required"
    if req.no_questions and (by_size if req.approval is None else req.approval):
        raise ValueError("approval needs a person, and no_questions says nobody is there; switch one of them off"
                         + (" (a large run has approval on unless you switch it off)" if req.size == "large" else ""))
    if req.merge and not req.push:
        raise ValueError("merge needs push")
    if req.deploy and not req.merge:
        raise ValueError("deploy needs merge")
    return StartRequest(req.problem, repo, ref, req.stack, test_cmd, req.coder, req.push, team, req.no_questions,
                        req.merge, req.deploy, req.approval, req.size)


def _slug(text: str, limit: int = 30) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-") or "run"


def is_pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        tasklist = shutil.which("tasklist") or "tasklist"
        try:
            out = subprocess.run(
                [tasklist, "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True, check=False,
                timeout=15,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return False
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, owned by someone else
        return True
    except OSError:
        return False
    return True


def _host_allowed(hostname: str | None, bind_host: str) -> bool:
    """Loopback names, the configured bind host, and (when bound to every interface) IP literals.

    Names other than localhost / the bind host are refused: that is what stops DNS rebinding.
    """
    if not hostname:
        return False
    hostname = hostname.lower()
    if hostname == "localhost" or hostname == bind_host.lower():
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    try:
        return ipaddress.ip_address(bind_host).is_unspecified  # LAN mode: reach it by IP
    except ValueError:
        return False


STOP_WAIT_S = 5.0  # how long Stop waits for the run process to disappear after the kill


def _signal_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except OSError:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _gone(pid: int) -> bool:
    """True once `pid` no longer exists; a child of this process is reaped first (a zombie still answers kill 0)."""
    try:
        os.waitpid(pid, getattr(os, "WNOHANG", 1))
    except OSError:  # not our child, or already reaped
        pass
    return not is_pid_alive(pid)


def kill_pid_tree(pid: int, term_wait_s: float = 10.0) -> None:
    """Kill `pid` and its children: taskkill /T /F on Windows; on POSIX SIGTERM to the process group (it leads its
    own), so the CLI can kill the coder/test/install processes it started in their own sessions, then SIGKILL
    after `term_wait_s` if it is still there."""
    if sys.platform == "win32":
        subprocess.run([shutil.which("taskkill") or "taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, check=False)
        return
    _signal_group(pid, signal.SIGTERM)
    deadline = time.monotonic() + term_wait_s
    while not _gone(pid):
        if time.monotonic() >= deadline:
            _signal_group(pid, signal.SIGKILL)
            _gone(pid)
            return
        time.sleep(0.1)


class JobManager:
    def __init__(self, settings: Settings, spawn=subprocess.Popen, project_root: Path = ROOT):
        self.settings = settings
        self.spawn = spawn
        self.project_root = Path(project_root)
        self._lock = threading.Lock()
        self._procs: dict[str, object] = {}  # run_id -> process handle, only for runs this server started

    @property
    def active_file(self) -> Path:
        return self.settings.runs_root / "active.json"

    def run_dir(self, run_id: str) -> Path:
        """The run's folder; KeyError when the id is malformed or the run does not exist."""
        root = self.settings.runs_root
        if not RUN_ID.fullmatch(run_id) or run_id.startswith(("_", ".")):
            raise KeyError(run_id)
        path = root / run_id
        if not path.is_dir() or path.resolve().parent != root.resolve():
            raise KeyError(run_id)
        return path

    def _alive(self, run_id: str, pid: int) -> bool:
        proc = self._procs.get(run_id)
        poll = getattr(proc, "poll", None)
        if proc is not None and getattr(proc, "pid", None) == pid and poll is not None:
            return poll() is None  # our own child: also reaps a zombie that os.kill(pid, 0) would still see
        return is_pid_alive(pid)

    def active(self) -> dict | None:
        try:
            data = json.loads(self.active_file.read_text(encoding="utf-8"))
            run_id, pid, started = str(data["run_id"]), int(data["pid"]), float(data.get("started_ts", 0.0))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not self._alive(run_id, pid):
            return None
        log = self.settings.runs_root / run_id / "events.jsonl"
        try:
            events = RunLog(log).read()
        except (OSError, ValueError):
            events = []
        if any(e.get("kind") == "run_end" and e.get("ts", 0) >= started for e in events):
            return None  # finished; the process is just winding down
        return {"run_id": run_id, "pid": pid, "started_ts": started}

    def _launch(self, run_id: str, argv: list[str], log_mode: str) -> None:
        runs_root = self.settings.runs_root
        env = child_env(self.settings, {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                                        "FACTORY_RUNS_ROOT": str(runs_root)})
        flags: dict = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" \
            else {"start_new_session": True}
        with open(str(runs_root / f"{run_id}.console.log"), log_mode) as console:
            proc = self.spawn(argv, cwd=self.project_root, env=env, stdin=subprocess.DEVNULL, stdout=console,
                              stderr=subprocess.STDOUT, **flags)
        self._procs[run_id] = proc
        write_atomic(self.active_file, json.dumps({"run_id": run_id, "pid": proc.pid, "started_ts": time.time()}))

    def start(self, req: StartRequest) -> str:
        req = validate(req)
        with self._lock:
            if self.active() is not None:
                raise Busy("a run is already active")
            runs_root = self.settings.runs_root
            base = f"{datetime.now():%Y%m%d-%H%M%S}-{_slug(req.problem.strip().splitlines()[0])}"
            run_id, n = base, 1
            while (runs_root / run_id).exists() or (runs_root / f"{run_id}.console.log").exists():
                n += 1
                run_id = f"{base}-{n}"
            inbox = runs_root / "_inbox"
            inbox.mkdir(parents=True, exist_ok=True)
            problem_file = inbox / f"{run_id}.md"
            problem_file.write_text(req.problem, encoding="utf-8", newline="\n")
            argv = [sys.executable, "-m", "factory.cli", "run", "--problem", str(problem_file),
                    f"--repo={req.repo}", "--run-id", run_id]
            # `--flag=value` keeps a free-text value that starts with "-" from being read as a flag.
            for flag, value in (("--ref", req.ref), ("--test-cmd", req.test_cmd), ("--coder", req.coder),
                                ("--team", req.team)):
                if value:
                    argv.append(f"{flag}={value}")
            if req.stack != "auto":
                argv += ["--stack", req.stack]
            if req.push:
                argv.append("--push")
            if req.merge:
                argv.append("--merge")
            if req.deploy:
                argv.append("--deploy")
            if req.no_questions:
                argv.append("--no-questions")
            if req.approval is not None:
                argv += ["--approval", "required" if req.approval else "off"]
            if req.size is not None:
                argv += ["--size", req.size]
            self._launch(run_id, argv, "wb")
            return run_id

    def resume(self, run_id: str) -> None:
        self.run_dir(run_id)  # KeyError if unknown
        with self._lock:
            if self.active() is not None:
                raise Busy("a run is already active")
            self._launch(run_id, [sys.executable, "-m", "factory.cli", "resume", run_id], "ab")

    def stop(self, run_id: str) -> bool:
        with self._lock:
            current = self.active()
            if current is None or current["run_id"] != run_id:
                return False
            pid = current["pid"]
            kill_pid_tree(pid)
            deadline = time.monotonic() + STOP_WAIT_S
            while self._alive(run_id, pid):  # our own child is reaped by poll()
                if time.monotonic() >= deadline:
                    return False  # still running: keep active.json so a Resume cannot start a second writer
                time.sleep(0.1)
            self._procs.pop(run_id, None)
            self.active_file.unlink(missing_ok=True)
            return True


class _HttpError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _started_ts(run_dir: Path) -> float:
    try:
        with (run_dir / "events.jsonl").open(encoding="utf-8") as f:
            return float(json.loads(f.readline())["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return run_dir.stat().st_ctime


def list_runs(runs_root: Path) -> list[dict]:
    rows = []
    for d in runs_root.iterdir() if runs_root.is_dir() else []:
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        status = _read_json(d / "status.json", {})
        features = status.get("features") or []
        done = status.get("features_done")
        rows.append({
            "run_id": d.name,
            "verdict": status.get("verdict"),
            "features_done": done if done is not None else sum(f.get("status") == "done" for f in features),
            "features_total": len(features),
            "elapsed_s": status.get("elapsed_s"),
            "started_ts": _started_ts(d),
        })
    rows.sort(key=lambda r: (r["started_ts"], r["run_id"]), reverse=True)
    return rows


def make_server(settings: Settings, host: str = "127.0.0.1", port: int = 8765,
                jobs: JobManager | None = None) -> ThreadingHTTPServer:
    manager = jobs or JobManager(settings)
    bind_host = host
    server_started = time.time()

    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_TIMEOUT_S

        def log_message(self, format: str, *args) -> None:  # keep the terminal quiet
            pass

        # ---- plumbing
        def _send(self, body: bytes, content_type: str, code: int = 200) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, code: int = 200) -> None:
            self._send(json.dumps(payload).encode("utf-8"), "application/json", code)

        def _text_file(self, path: Path) -> None:
            try:
                body = path.read_bytes()
            except OSError:
                raise _HttpError(404, f"{path.name} not found") from None
            self._send(body, "text/plain; charset=utf-8")

        def _body(self) -> dict:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":  # a cross-site form or text/plain POST is refused; JSON forces a preflight
                raise _HttpError(415, "Content-Type must be application/json")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise _HttpError(400, "bad Content-Length") from None
            if length < 0:
                raise _HttpError(400, "bad Content-Length")
            if length > MAX_BODY:
                self.close_connection = True
                remaining = min(length, 4 * MAX_BODY)  # drain what we can so the client sees the 413, not a reset
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                raise _HttpError(413, f"request body is larger than {MAX_BODY // 1024} KB")
            raw = self.rfile.read(length) if length else b""
            if not raw.strip():
                return {}
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise _HttpError(400, "body must be JSON") from None
            if not isinstance(data, dict):
                raise _HttpError(400, "body must be a JSON object")
            return data

        def _run_dir(self, run_id: str) -> Path:
            try:
                return manager.run_dir(run_id)
            except KeyError:
                raise _HttpError(404, "no such run") from None

        def _check_origin(self) -> None:
            """403 unless Host (and Origin, when sent) name this machine: blocks DNS rebinding and cross-site calls."""
            host = urlsplit("//" + (self.headers.get("Host") or "")).hostname
            if not _host_allowed(host, bind_host):
                raise _HttpError(403, "forbidden host")
            origin = self.headers.get("Origin")
            if origin is not None and not _host_allowed(urlsplit(origin).hostname, bind_host):
                raise _HttpError(403, "forbidden origin")

        def _dispatch(self, method: str) -> None:
            try:
                self._check_origin()
                split = urlsplit(self.path)
                parts = [unquote(p) for p in split.path.split("/")]  # split first: %2f stays inside one segment
                query = parse_qs(split.query)
                self._route(method, split.path, parts, query)
            except _HttpError as exc:
                self._json({"error": exc.message}, exc.code)
            except TimeoutError:  # the client stalled; drop the connection without a traceback
                self.close_connection = True
            except ConnectionError:
                raise
            except Exception as exc:  # never leave the browser hanging on a handler bug
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        # ---- routes
        def _route(self, method: str, path: str, parts: list[str], query: dict) -> None:
            runs_root = settings.runs_root
            if method == "GET":
                if path in STATIC:
                    name, ctype = STATIC[path]
                    try:
                        self._send((UI_DIR / name).read_bytes(), ctype)
                    except OSError:
                        raise _HttpError(404, f"{name} not found") from None
                    return
                if path == "/status.json":  # latest snapshot; kept for the first-generation status page
                    self._send(_read_bytes(runs_root / "latest-status.json", b"{}"), "application/json")
                    return
                if path == "/status.md":
                    self._text_file(runs_root / "latest-status.md")
                    return
                if path == "/api/active":
                    self._json(manager.active())
                    return
                if path == "/api/runs":
                    self._json(list_runs(runs_root))
                    return
            if method == "POST" and path == "/api/runs":
                self._start()
                return
            if parts[:3] == ["", "api", "runs"] and len(parts) >= 4:
                self._run_route(method, parts[3], parts[4:], query)
                return
            raise _HttpError(404, "not found")

        def _start(self) -> None:
            data = self._body()
            known = StartRequest.__dataclass_fields__
            unknown = sorted(set(data) - set(known))
            if unknown:
                raise _HttpError(400, f"unknown field(s): {', '.join(unknown)}")
            try:
                run_id = manager.start(StartRequest(**{"problem": "", "repo": "", **data}))
            except ValueError as exc:
                raise _HttpError(400, str(exc)) from None
            except Busy as exc:
                raise _HttpError(409, str(exc)) from None
            self._json({"run_id": run_id}, 201)

        def _run_route(self, method: str, run_id: str, rest: list[str], query: dict) -> None:
            if method == "POST" and rest == ["stop"]:
                # a run that was just started has no folder yet, so stop is checked against active.json instead
                current = manager.active()
                if current is None or current["run_id"] != run_id:
                    self._run_dir(run_id)  # 404 for an unknown or malformed id
                self._json({"stopped": manager.stop(run_id)})
                return
            run_dir = self._run_dir(run_id)
            if method == "GET":
                if not rest:
                    status = _read_json(run_dir / "status.json", {})
                    if not isinstance(status, dict):
                        status = {}
                    status["questions"] = _read_json(run_dir / "questions.json", status.get("questions", []))
                    status["answers"] = _read_json(run_dir / "answers.json", {})
                    status["changes"] = list_changes(run_dir)
                    status["approval"] = read_request(run_dir)  # the plan's text too, which status.json leaves out
                    # the reporter rewrites status.json only every status_interval_s, so the page counts elapsed
                    # time on from when the snapshot was written, not from when it fetched it
                    try:
                        status["status_ts"] = (run_dir / "status.json").stat().st_mtime
                    except OSError:
                        status["status_ts"] = None
                    self._json(status)
                    return
                if rest == ["events"]:
                    self._events(run_dir, query)
                    return
                if rest == ["workflow"]:
                    self._workflow(run_id, run_dir, query)
                    return
                if rest in (["status.md"], ["report.md"]):
                    self._text_file(run_dir / rest[0])
                    return
            elif method == "POST" and len(rest) == 1:
                if rest[0] == "answers":
                    self._answers(run_dir)
                    return
                if rest[0] == "approval":
                    self._approval(run_id, run_dir)
                    return
                if rest[0] == "change":
                    self._change(run_id, run_dir)
                    return
                if rest[0] == "resume":
                    try:
                        manager.resume(run_id)
                    except Busy as exc:
                        raise _HttpError(409, str(exc)) from None
                    except KeyError:
                        raise _HttpError(404, "no such run") from None
                    self._json({"run_id": run_id})
                    return
            raise _HttpError(404, "not found")

        def _events(self, run_dir: Path, query: dict) -> None:
            try:
                after = int(query.get("after", ["0"])[0])
                if after < 0:
                    raise ValueError
            except ValueError:
                raise _HttpError(400, "after must be a non-negative integer") from None
            events = RunLog(run_dir / "events.jsonl").read()
            page = events[after:after + EVENTS_PAGE]
            self._json({"events": page, "next": after + len(page)})

        def _workflow(self, run_id: str, run_dir: Path, query: dict) -> None:
            feature = query.get("feature", [None])[0] or None
            if feature is not None and (len(feature) > 64 or not RUN_ID.fullmatch(feature)):
                raise _HttpError(400, "feature must be a feature id such as F3")
            status = _read_json(run_dir / "status.json", {})
            current = manager.active()
            graph = build_workflow(RunLog(run_dir / "events.jsonl").read(), status if isinstance(status, dict) else {},
                                   active=bool(current and current["run_id"] == run_id), now=time.time(),
                                   feature=feature)
            try:
                disk = shutil.disk_usage(settings.runs_root)
                graph["health"]["disk_free_gb"] = round(disk.free / 1e9, 1)
                graph["health"]["disk_free_pct"] = round(100 * disk.free / disk.total, 1)
            except OSError:
                graph["health"]["disk_free_gb"] = None
            graph["health"]["server_uptime_s"] = round(time.time() - server_started)
            self._json(graph)

        def _change(self, run_id: str, run_dir: Path) -> None:
            data = self._body()
            text = data.get("text")
            if set(data) != {"text"} or not isinstance(text, str):
                raise _HttpError(400, "send {\"text\": \"<the change request>\"}")
            try:
                name = submit_change(run_dir, text)
            except ValueError as exc:
                raise _HttpError(400, str(exc)) from None
            current = manager.active()
            self._json({"name": name, "running": bool(current and current["run_id"] == run_id)}, 201)

        def _approval(self, run_id: str, run_dir: Path) -> None:
            data = self._body()
            if not {"digest", "action"} <= set(data) <= {"digest", "action", "note", "by"} or \
                    not all(isinstance(v, str) for v in data.values()):
                raise _HttpError(400, 'send {"digest": "...", "action": "approve" or "change", "note": "", "by": ""}')
            try:
                save_decision(run_dir, **data)
            except StaleDecision as exc:
                raise _HttpError(409, str(exc)) from None
            except ValueError as exc:
                raise _HttpError(400, str(exc)) from None
            current = manager.active()
            self._json({"running": bool(current and current["run_id"] == run_id)})

        def _answers(self, run_dir: Path) -> None:
            data = self._body()
            if not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
                raise _HttpError(400, "answers must map question ids to text")
            from factory.questions import save_answers  # lazy: only the answers route needs it

            save_answers(run_dir, data)
            self._json({"saved": True})

    return ThreadingHTTPServer((host, port), Handler)


def _read_bytes(path: Path, default: bytes) -> bytes:
    try:
        return path.read_bytes()
    except OSError:  # no run yet, or the reporter is replacing the file
        return default
