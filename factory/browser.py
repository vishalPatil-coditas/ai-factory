"""Start the finished app and check it in a real browser (factory/browser_check.py), at the end of a run.

Hidden tests click through the app like a person, so the factory does too before it delivers: start the app with
`app_start_cmd` (else the repo's `dev` script, else every workspace package's `dev` in parallel, else `start`), wait
until `app_url` answers, open it in headless Chromium, click through its links and screenshot each page. The result
is one `browser_check` event (`passed`, `failed` or `not_checked` with the reason); the screenshots go into the
run's trail (factory-logs/). It reports and never changes the verdict or blocks a push. The app is stopped
afterwards, whatever happened.

Before starting it, a URL that already answers means some other program holds the port: the check is skipped rather
than run against the wrong app.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from factory.proc import kill_tree
from factory.services import package_manager
from factory.stacks import pnpm_scripts

AGENT = "verifier"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
POLL_S = 2.0
STOP_WAIT_S = 10
TAIL_CHARS = 800


def start_command(repo: Path, configured: list[str]) -> list[str] | None:
    if configured:
        return list(configured)
    scripts = pnpm_scripts(repo)
    manager = package_manager(repo)
    if "dev" in scripts:
        return [manager, "run", "dev"]
    if manager == "pnpm" and (repo / "pnpm-workspace.yaml").is_file():
        return ["pnpm", "-r", "--parallel", "run", "dev"]
    if "start" in scripts:
        return [manager, "run", "start"]
    return None


def answers(url: str, timeout: float = 3.0) -> bool:
    """True when something serves `url` (any reply below 500)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return int(getattr(response, "status", 200)) < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except Exception:
        return False


def _tail(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-TAIL_CHARS:]
    except OSError:
        return ""


def _run_check(url: str, out: Path, settings) -> dict:
    cmd = [sys.executable, "-m", "factory.browser_check", url, str(out), "--max-pages", str(settings.browser_max_pages)]
    try:
        done = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=settings.browser_timeout_s, check=False)
    except subprocess.TimeoutExpired:
        return {"ok": None, "pages": [], "error": f"the browser check took longer than {settings.browser_timeout_s}s"}
    lines = [line for line in (done.stdout or "").splitlines() if line.strip().startswith("{")]
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        return {"ok": None, "pages": [], "error": f"no result from the browser check: {(done.stderr or '')[-300:]}"}


def check_app(repo: Path, run_dir: Path, settings, log, popen=subprocess.Popen, is_up=answers, run_check=_run_check,
              sleep=time.sleep, now=time.monotonic) -> dict | None:
    """Start, check, stop. The `browser_check` event's fields; None when the check is off or the repo has no app."""
    repo, run_dir = Path(repo), Path(run_dir)
    if not settings.browser_check or not (repo / "package.json").is_file():
        return None
    url = settings.app_url
    record: dict = {"status": "not_checked", "url": url, "pages": [], "reason": ""}
    cmd = start_command(repo, settings.app_start_cmd)
    if cmd is None:
        record["reason"] = "no app_start_cmd, and the repo has no dev or start script"
    elif is_up(url):
        record["reason"] = f"something already answers at {url} before the app started; stop it or set app_url"
    else:
        record["cmd"] = cmd
        _start_and_check(repo, run_dir, settings, cmd, record, popen, is_up, run_check, sleep, now)
    log.log(AGENT, "browser_check", **record)
    return record


def _start_and_check(repo, run_dir, settings, cmd, record, popen, is_up, run_check, sleep, now) -> None:
    out = run_dir / "browser"
    out.mkdir(parents=True, exist_ok=True)
    app_log = out / "app.log"
    env = {**os.environ, "BROWSER": "none"}  # a dev server must not open a window
    with app_log.open("w", encoding="utf-8") as log_file:
        try:
            proc = popen(cmd, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
                         start_new_session=sys.platform != "win32")
        except OSError as exc:
            record["reason"] = f"cannot start the app: {exc}"
            return
        try:
            deadline = now() + settings.app_start_timeout_s
            while not is_up(record["url"]):
                if proc.poll() is not None:
                    record["reason"] = f"the app exited (code {proc.returncode}) before {record['url']} answered"
                    record["tail"] = _tail(app_log)
                    return
                if now() >= deadline:
                    record["reason"] = f"{record['url']} did not answer within {settings.app_start_timeout_s}s"
                    record["tail"] = _tail(app_log)
                    return
                sleep(POLL_S)
            result = run_check(record["url"], out, settings)
            record["pages"] = result.get("pages") or []
            ok = result.get("ok")
            record["status"] = "passed" if ok is True else "failed" if ok is False else "not_checked"
            record["reason"] = result.get("error") or ""
            record["screenshots"] = [str(out / p["screenshot"]) for p in record["pages"] if p.get("screenshot")]
        finally:
            if proc.poll() is None:
                kill_tree(proc)
            try:
                proc.wait(timeout=STOP_WAIT_S)
            except Exception:
                pass
