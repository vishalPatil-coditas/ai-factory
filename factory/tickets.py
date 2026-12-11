"""Failures after delivery become tickets: a GitHub issue plus a change request for the run.

When the pull request's CI checks fail, or the deploy workflow (the post-deploy check) fails, `ticket_failure` opens a
GitHub issue (`gh issue create`) naming the failing checks with a log excerpt (`gh run view --log-failed`), and queues
the same text with `submit_change`, so the run plans it as a change request: at once if it is still between
features, else on `factory resume`.

Loop guards, recorded in `<run_dir>/tickets.json`: at most `tickets_max` tickets per run, and never two for the same
failure (same kind and the same set of failing check names). Log text is scrubbed (`factory.secrets.redact`, URL
credentials) before it leaves the machine. Best effort throughout: every outcome is a `ticket` or `ticket_skipped`
event and nothing here raises or changes a verdict.
"""

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from factory.changes import submit_change
from factory.fsutil import write_atomic
from factory.intake import redact_url
from factory.secrets import redact

AGENT = "orchestrator"
TICKETS_FILE = "tickets.json"
EXCERPT_CHARS = 3000
RUNS_WITH_LOGS = 2
_FAILED = ("failure", "cancelled", "timed_out", "startup_failure")
_RUN_ID = re.compile(r"/actions/runs/(\d+)")
_ISSUE_URL = re.compile(r"https://[^\s]+/issues/(\d+)")


def fingerprint(kind: str, names: list[str]) -> str:
    return hashlib.sha1(json.dumps([kind, sorted(set(names))]).encode("utf-8")).hexdigest()[:16]


def scrub(text: str) -> str:
    return redact(redact_url(text))


def _load(run_dir: Path) -> list[dict]:
    try:
        data = json.loads((Path(run_dir) / TICKETS_FILE).read_text(encoding="utf-8"))
        return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _json(text: str) -> Any:
    from factory.ship import _json as first_json, _NO_JSON

    value = first_json(text)
    return None if value is _NO_JSON else value


def _log_of(gh, repo: str, run_id: str) -> str:
    out = gh.run(["run", "view", str(run_id), "--repo", repo, "--log-failed"], 120)
    text = out.output if out.returncode == 0 and not out.timed_out else ""
    return text[-EXCERPT_CHARS:]


def failed_runs_excerpt(gh, repo: str, branch: str, sha: str = "") -> str:
    """The failed-step logs of the newest failed workflow runs on `branch` (for `sha` when given)."""
    listed = gh.run(["run", "list", "--repo", repo, "--branch", branch, "--limit", "20",
                     "--json", "databaseId,name,conclusion,headSha"])
    runs = _json(listed.output) if listed.returncode == 0 else None
    if not isinstance(runs, list):
        return ""
    failed = [r for r in runs if isinstance(r, dict) and r.get("conclusion") in _FAILED
              and (not sha or not r.get("headSha") or r.get("headSha") == sha)]
    parts = []
    for r in failed[:RUNS_WITH_LOGS]:
        log = _log_of(gh, repo, str(r.get("databaseId")))
        if log:
            parts.append(f"--- {r.get('name', 'workflow')} ---\n{log}")
    return "\n".join(parts)[-EXCERPT_CHARS:]


def ticket_text(kind: str, names: list[str], run_id: str, branch: str, sha: str, pr_number: int | None,
                excerpt: str, link: str = "") -> tuple[str, str]:
    """(title, body). The body is the issue text and the change request text."""
    what = "CI checks failed" if kind == "checks" else "Deploy failed"
    title = f"factory: {what}: {', '.join(names)[:80]}"
    lines = [f"## {what} after the factory delivered run {run_id}", "",
             f"Failing: {', '.join(names) or 'unknown'}",
             f"Branch: {branch}" + (f", pull request #{pr_number}" if pr_number else "") + (f", commit {sha[:10]}"
                                                                                           if sha else "")]
    if link:
        lines.append(f"Run: {link}")
    lines += ["", "Fix the code so these checks pass again. Do not weaken, skip or delete the checks or their tests.",
              "", "### Log excerpt (secrets removed)", "", "```text", excerpt.strip() or "(no log available)", "```",
              "", "Opened automatically by the factory (auto-ticket); the same text was queued as a change request."]
    return title, scrub("\n".join(lines))


def ticket_failure(inp, gh, repo: str, kind: str, names: list[str], pr_number: int | None = None,
                   run_url: str = "") -> dict:
    """Open the issue and queue the change request, unless switched off, a duplicate or over the cap. Never raises."""
    settings, log = inp.settings, inp.log
    try:
        if not getattr(settings, "tickets", False):
            return {"skipped": "tickets are off"}
        names = sorted({str(n) for n in names if str(n).strip()}) or [kind]
        key = fingerprint(kind, names)
        done = _load(inp.run_dir)
        if any(t.get("fingerprint") == key for t in done):
            log.log(AGENT, "ticket_skipped", failure=kind, names=names, reason="this failure was already ticketed")
            return {"skipped": "duplicate"}
        if len(done) >= max(0, settings.tickets_max):
            log.log(AGENT, "ticket_skipped", failure=kind, names=names,
                    reason=f"the run already opened {len(done)} auto-ticket(s) (tickets_max = {settings.tickets_max})")
            return {"skipped": "cap"}
        match = _RUN_ID.search(run_url or "")
        excerpt = _log_of(gh, repo, match.group(1)) if match else failed_runs_excerpt(gh, repo, inp.branch,
                                                                                   inp.pushed_sha)
        title, body = ticket_text(kind, names, inp.run_id, inp.branch, inp.pushed_sha, pr_number, excerpt, run_url)
        body_file = Path(inp.run_dir) / f"ticket-{key}.md"
        write_atomic(body_file, body)
        created = gh.run(["issue", "create", "--repo", repo, "--title", title, "--body-file", str(body_file)])
        found = _ISSUE_URL.search(created.output) if created.returncode == 0 and not created.timed_out else None
        issue_url = found.group(0) if found else ""
        issue_error = "" if found else scrub(" ".join(created.output.split()))[:300] or "gh issue create failed"
        try:
            change = submit_change(Path(inp.run_dir), body)
            change_error = ""
        except (OSError, ValueError) as exc:
            change, change_error = "", f"{type(exc).__name__}: {exc}"[:300]
        record = {"fingerprint": key, "kind": kind, "names": names, "issue": issue_url, "change": change,
                  "ts": time.time()}
        if issue_url or change:
            write_atomic(Path(inp.run_dir) / TICKETS_FILE, json.dumps([*done, record], indent=2))
        fields: dict[str, Any] = {"failure": kind, "names": names, "ok": bool(issue_url and change), "issue": issue_url,
                                  "change": change, "fingerprint": key}
        if issue_error:
            fields["issue_error"] = issue_error
        if change_error:
            fields["change_error"] = change_error
        log.log(AGENT, "ticket", **fields)
        return fields
    except Exception as exc:
        try:
            log.log(AGENT, "ticket", failure=kind, ok=False, error=scrub(f"{type(exc).__name__}: {exc}")[:300])
        except Exception:
            pass
        return {"error": str(exc)}
