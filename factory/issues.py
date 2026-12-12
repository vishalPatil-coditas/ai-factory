"""New GitHub issues become change requests: stories that arrive during the run.

With `issues` on and a GitHub repo URL, the run lists the repo's open issues (`gh issue list`) each time it looks for
change requests: before every feature and at the end of the pass. An issue opened at or after the run's start (its
`createdAt`) is new; it is queued once with `submit_change`, as "GitHub issue #N: title" plus its body, and the run
plans it like any change request. The factory's own auto-tickets (title `factory: ...`) are skipped: they already
queue their change request.

`<run_dir>/issues.json` records which issue became which request, so a resumed run never takes one twice. Best
effort: a missing `gh`, no network or a bad reply is one `issues_poll` event and nothing else.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from factory.changes import MAX_CHANGE_CHARS, submit_change
from factory.fsutil import write_atomic
from factory.ship import _NO_JSON, Gh, _json, github_repo
from factory.tickets import scrub

AGENT = "orchestrator"
ISSUES_FILE = "issues.json"
LIST_LIMIT = 100
OWN_PREFIX = "factory:"


def _load(run_dir: Path) -> dict[str, str]:
    try:
        data = json.loads((Path(run_dir) / ISSUES_FILE).read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _created_ts(issue: dict) -> float | None:
    try:
        return datetime.fromisoformat(str(issue.get("createdAt", ""))).timestamp()
    except ValueError:
        return None


def change_text(issue: dict) -> str:
    title = " ".join(str(issue.get("title", "")).split())
    body = str(issue.get("body") or "").strip()
    text = f"GitHub issue #{issue.get('number')}: {title}\n\n{body}".strip()
    return scrub(text)[:MAX_CHANGE_CHARS]


def new_issues(issues: list[dict], since_ts: float, taken: dict[str, str]) -> list[dict]:
    """The issues to queue now, oldest first."""
    out = []
    for issue in issues:
        number, created = issue.get("number"), _created_ts(issue)
        if not isinstance(number, int) or str(number) in taken or created is None or created < since_ts:
            continue
        if str(issue.get("title", "")).strip().lower().startswith(OWN_PREFIX):
            continue
        out.append(issue)
    return sorted(out, key=lambda i: i["number"])


def poll(run_dir: Path, url: str | None, since_ts: float, settings, log, gh: Gh | None = None) -> list[str]:
    """Queue every new issue as a change request; the names queued. Never raises."""
    if not getattr(settings, "issues", False):
        return []
    repo = github_repo(url)
    if repo is None:
        return []
    try:
        gh = gh or Gh()
        listed = gh.run(["issue", "list", "--repo", repo, "--state", "open", "--limit", str(LIST_LIMIT),
                         "--json", "number,title,body,createdAt"])
        issues = _json(listed.output) if listed.returncode == 0 and not listed.timed_out else _NO_JSON
        if not isinstance(issues, list):
            log.log(AGENT, "issues_poll", ok=False, error=scrub(" ".join(listed.output.split()))[:300])
            return []
        taken = _load(run_dir)
        queued = []
        for issue in new_issues([i for i in issues if isinstance(i, dict)], since_ts, taken):
            name = submit_change(Path(run_dir), change_text(issue))
            taken[str(issue["number"])] = name
            write_atomic(Path(run_dir) / ISSUES_FILE, json.dumps(taken, indent=2))
            log.log(AGENT, "issue_taken", number=issue["number"], title=str(issue.get("title", ""))[:200],
                    change=name)
            queued.append(name)
        return queued
    except Exception as exc:
        fields: dict[str, Any] = {"ok": False, "error": scrub(f"{type(exc).__name__}: {exc}")[:300]}
        try:
            log.log(AGENT, "issues_poll", **fields)
        except Exception:
            pass
        return []
