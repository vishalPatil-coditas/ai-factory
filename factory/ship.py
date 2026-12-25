"""GitHub delivery through the `gh` CLI: pull request, review comment, merge gates, checks, merge, deploy.

Runs at the end of a run, after the branch has been pushed. Every step returns a small result object and never raises
(a failure is `ok=False` with a short, URL-redacted message); nothing here can change a run's verdict.

All `gh` calls go through one injectable runner (`GhRunner`), and polling through an injectable `sleep` / `now`, so the
whole flow is tested with a scripted fake and no waiting. The default runner passes the full environment to `gh`
(it is our own trusted tool and needs GH_TOKEN / GITHUB_TOKEN when those are set); the repo's code never sees it.

Safety rules: a merge is always `--squash --match-head-commit <the sha we pushed>`; never `--admin`, never `--auto`,
never `--delete-branch`. GitHub does not let an account approve its own pull request, so the review is a comment.
"""

import functools
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

from factory.config import Settings
from factory.events import RunLog
from factory.fsutil import write_atomic
from factory.intake import redact_url
from factory.proc import ProcessOutcome, run_with_timeout
from factory.reporter import build_line

AGENT = "orchestrator"
GhRunner = Callable[[list[str], float], ProcessOutcome]

GH_TIMEOUT_S = 60.0
CHECKS_POLL_S = 15
CHECKS_GRACE_S = 60  # no checks reported this long after the PR was created or updated: there are none
RUN_POLL_S = 10  # looking for the deploy run a push started
RUN_FIND_S = 60
DISPATCH_POLL_S = 5  # looking for the run a workflow_dispatch started
CLOCK_SKEW_S = 30
WATCH_POLL_S = 10
BODY_MAX_CHARS = 60000
TITLE_MAX_CHARS = 70
ERROR_MAX_CHARS = 500

_NO_PROMPT_ENV = {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1"}


def default_runner(args: list[str], timeout: float) -> ProcessOutcome:
    env = {**os.environ, **_NO_PROMPT_ENV}  # not scrubbed on purpose: gh needs GH_TOKEN / GITHUB_TOKEN
    return run_with_timeout(["gh", *args], env, timeout)


# ---- plumbing ----

def _err(text: object) -> str:
    return redact_url(" ".join(str(text).split()))[:ERROR_MAX_CHARS]


@dataclass
class Gh:
    """The `gh` runner plus the clocks that polling uses; every one of them is replaceable in tests."""

    runner: GhRunner = default_runner
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic  # elapsed time
    wall: Callable[[], float] = time.time  # compared with the timestamps GitHub returns

    def run(self, args: list[str], timeout: float = GH_TIMEOUT_S) -> ProcessOutcome:
        """Never raises for a missing or slow `gh`: those become a failed outcome with a clear message."""
        try:
            return self.runner(args, timeout)
        except FileNotFoundError:
            return ProcessOutcome(returncode=127, output="gh CLI not installed", timed_out=False)
        except OSError as exc:
            return ProcessOutcome(returncode=127, output=f"cannot run gh: {exc}", timed_out=False)


def _ok(outcome: ProcessOutcome) -> bool:
    return outcome.returncode == 0 and not outcome.timed_out


def _fail_text(outcome: ProcessOutcome) -> str:
    if outcome.timed_out:
        return "gh timed out"
    return _err(outcome.output.strip() or f"gh exited with code {outcome.returncode}")


_NO_JSON = object()


def _json(text: str) -> Any:
    """The first JSON value in `text` (gh may print a warning around it), or `_NO_JSON`."""
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "[{":
            try:
                return decoder.raw_decode(text, i)[0]
            except ValueError:
                continue
    return _NO_JSON


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _contained(failure: Callable[[str], Any]):
    """A step must not raise: whatever goes wrong becomes `failure(message)`."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                return failure(_err(f"{type(exc).__name__}: {exc}"))
        return wrapper
    return decorate


# ---- results ----

@dataclass
class BaseResult:
    ok: bool
    branch: str = ""
    error: str = ""


@dataclass
class PrResult:
    ok: bool
    action: str = ""  # created | updated
    number: int | None = None
    url: str = ""
    draft: bool = False
    base: str = ""
    error: str = ""


@dataclass
class StepResult:
    ok: bool
    error: str = ""


@dataclass
class ChecksResult:
    result: Literal["passed", "failed", "none", "timeout", "error"]
    failed: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    error: str = ""


@dataclass
class MergeResult:
    ok: bool
    sha: str = ""
    reason: str = ""


@dataclass
class DeployResult:
    ok: bool
    workflow: str = ""
    triggered: bool = False
    conclusion: str = ""
    url: str = ""
    reason: str = ""


@dataclass
class ShipResult:
    pr_number: int | None = None
    pr_url: str = ""
    merged: bool = False


@dataclass
class ShipInput:
    """Everything the GitHub steps need from the finished run."""

    settings: Settings
    url: str  # the repo URL the branch was pushed to
    branch: str  # factory/<run_id>
    run_id: str
    ref: str | None
    pushed_sha: str
    verdict: str
    features: list  # FeatureState
    build: Any  # BuildResult | None
    events: list[dict]
    body: str  # the PR body (the report without local paths)
    problem: str
    run_dir: Path
    log: RunLog


# ---- repo and PR text ----

_GITHUB_URLS = (
    re.compile(r"^https://(?:[^/\s]*@)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE),
    re.compile(r"^ssh://git@github\.com(?::22)?/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE),
    re.compile(r"^git@github\.com:([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE),
)


def github_repo(url: str | None) -> str | None:
    """`owner/repo` for a github.com remote (https with or without `user:token@`, ssh://, scp-style), else None."""
    text = (url or "").strip()
    for pattern in _GITHUB_URLS:
        match = pattern.match(text)
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    return None


def pr_title(problem: str, run_id: str) -> str:
    for line in problem.splitlines():
        text = line.strip().lstrip("#").strip()
        if text:
            return f"factory: {text}"[:TITLE_MAX_CHARS].rstrip()
    return f"factory: {run_id}"


def _cap_body(text: str) -> str:
    if len(text) <= BODY_MAX_CHARS:
        return text
    return text[: BODY_MAX_CHARS - 60].rstrip() + "\n\n(truncated: the full report is in the run folder)\n"


def _one(text: object, limit: int = 300) -> str:
    return " ".join(str(text).split())[:limit]


def review_body(features: list, build: Any, events: list[dict]) -> str:
    """The factory's review as a comment: per feature the verdict, the Reviewer's last required changes and the
    standards hits, then the build result."""
    lines = ["## Factory review", ""]
    for f in features:
        mine = [e for e in events if e.get("feature") == f.id]
        reviewer = {True: "approved", False: "not approved", None: "n/a"}[f.reviewer_approved]
        lines += [f"### {f.id}: {_one(f.title, 120)}", "", f"- Status: {f.status}"
                  + (f" ({_one(f.summary, 200)})" if f.status == "skipped" else ""), f"- Reviewer: {reviewer}"]
        reviews = [e for e in mine if e.get("kind") in ("review", "review_capped")]
        changes = (reviews[-1].get("required_changes") or []) if reviews else []
        if changes:
            lines.append("- Required changes (last review):")
            lines += [f"  - {_one(c)}" for c in changes]
        dropped = [c for e in mine if e.get("kind") == "review_uncited_dropped" for c in e.get("dropped") or []]
        if dropped:
            lines.append("- Reviewer points dropped (cited no checklist item, rule, security problem or criterion):")
            lines += [f"  - {_one(c)}" for c in dropped]
        for kind, label in (("standards_found", "Standards fixed"), ("standards_waived", "Standards waived"),
                            ("security_found", "Security fixed"), ("security_waived", "Security waived")):
            hits = [hit for e in mine if e.get("kind") == kind for hit in e.get("hits") or e.get("findings") or []]
            if hits:
                lines.append(f"- {label}: {_one('; '.join(str(h) for h in hits), 600)}")
        lines.append("")
    lines.append(build_line(build.status, build.cmd, build.tail if build.status == "not_checked" else "")
                 if build is not None else "Build: not run")
    return _cap_body("\n".join(lines) + "\n")


# ---- merge gates ----

def merge_blockers(verdict: str, features: list, build: Any, events: list[dict]) -> list[str]:
    """Why this run must not be merged automatically; empty means every gate is open."""
    reasons = []
    if verdict != "full_green":
        reasons.append(f"the verdict is {verdict}, not full_green")
    unapproved = [f.id for f in features if f.reviewer_approved is not True]
    if unapproved:
        reasons.append(f"the reviewer did not approve: {', '.join(unapproved)}")
    if build is not None and build.status == "failed":
        reasons.append("the build check failed")
    if any(e.get("kind") == "standards_waived" for e in events):
        reasons.append("a house standards hit was waived and is still in the code")
    if any(e.get("kind") == "secrets_found" for e in events):
        reasons.append("the secrets scan found something during the run")
    if any(e.get("kind") == "security_waived" for e in events):
        reasons.append("a high-severity security finding was waived and is still in the code")
    cut = sorted({path for e in events if e.get("kind") == "review_partial" for path in e.get("files") or []})
    if cut:
        reasons.append(f"the reviewer did not see the whole change: {', '.join(cut[:10])}")
    return reasons


# ---- steps ----

@_contained(lambda msg: BaseResult(False, error=msg))
def choose_base(gh: Gh, repo: str, pr_base: str, ref: str | None) -> BaseResult:
    """`pr_base` if set; else the run's --ref when it is a branch on the remote; else the default branch."""
    if pr_base.strip():
        return BaseResult(True, pr_base.strip())
    if ref and ref.strip():
        found = gh.run(["api", f"repos/{repo}/branches/{quote(ref.strip(), safe='/')}"])
        if _ok(found):
            return BaseResult(True, ref.strip())
    out = gh.run(["repo", "view", repo, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name"])
    if not _ok(out):
        return BaseResult(False, error=_fail_text(out))
    name = _last_line(out.output)
    return BaseResult(True, name) if name else BaseResult(False, error="could not read the default branch")


_PR_URL = re.compile(r"https://[^\s]+/pull/(\d+)")


@_contained(lambda msg: PrResult(False, error=msg))
def open_pr(gh: Gh, repo: str, branch: str, base: str, title: str, body_file: Path, draft: bool) -> PrResult:
    """Update the open PR for `branch` (title, body, draft state) or create one."""
    listed = gh.run(["pr", "list", "--repo", repo, "--head", branch, "--state", "open",
                     "--json", "number,url,isDraft"])
    if not _ok(listed):
        return PrResult(False, error=_fail_text(listed))
    found = _json(listed.output)
    if found is _NO_JSON or not isinstance(found, list):
        return PrResult(False, error=_err(f"unexpected gh output: {listed.output}"))
    if found:
        pr = found[0]
        number, url, is_draft = int(pr["number"]), str(pr.get("url") or ""), bool(pr.get("isDraft"))
        edited = gh.run(["pr", "edit", str(number), "--repo", repo, "--title", title, "--body-file", str(body_file)])
        if not _ok(edited):
            return PrResult(False, "updated", number, url, is_draft, base, _fail_text(edited))
        error = ""
        if draft != is_draft:
            ready = gh.run(["pr", "ready", str(number), "--repo", repo, *(["--undo"] if draft else [])])
            if _ok(ready):
                is_draft = draft
            else:
                error = _fail_text(ready)  # the PR is updated; only its draft state could not be changed
        return PrResult(True, "updated", number, url, is_draft, base, error)
    args = ["pr", "create", "--repo", repo, "--head", branch, "--base", base, "--title", title,
            "--body-file", str(body_file)]
    created = gh.run([*args, *(["--draft"] if draft else [])])
    if not _ok(created):
        return PrResult(False, error=_fail_text(created))
    match = _PR_URL.search(created.output)
    if not match:
        return PrResult(False, error=_err(f"could not read the PR url from: {created.output}"))
    return PrResult(True, "created", int(match.group(1)), match.group(0), draft, base)


@_contained(lambda msg: StepResult(False, msg))
def post_review(gh: Gh, repo: str, number: int, body_file: Path) -> StepResult:
    out = gh.run(["pr", "review", str(number), "--repo", repo, "--comment", "--body-file", str(body_file)])
    return StepResult(True) if _ok(out) else StepResult(False, _fail_text(out))


def _bucket_counts(checks: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for check in checks:
        bucket = str(check.get("bucket") or "pending")
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts


@_contained(lambda msg: ChecksResult("error", error=msg))
def wait_for_checks(gh: Gh, repo: str, number: int, timeout_s: float) -> ChecksResult:
    """Poll the PR's checks every 15 s: any `fail` / `cancel` is failed, all `pass` / `skipping` is passed.
    No checks at all 60 s after the PR was created or updated means there are none (the repo has no CI)."""
    started = gh.now()
    unreadable = 0
    last_error = ""
    while True:
        out = gh.run(["pr", "checks", str(number), "--repo", repo, "--json", "name,state,bucket"])
        # gh exits non-zero while checks are pending and when one failed: read the JSON whatever the exit code
        checks = _json(out.output)
        if "no checks reported" in out.output.lower() and checks is _NO_JSON:
            checks = []
        if isinstance(checks, list):
            unreadable = 0
            counts = _bucket_counts(checks)
            failed = [str(c.get("name")) for c in checks if c.get("bucket") in ("fail", "cancel")]
            if failed:
                return ChecksResult("failed", failed, counts)
            if checks and all(c.get("bucket") in ("pass", "skipping") for c in checks):
                return ChecksResult("passed", [], counts)
            if not checks and gh.now() - started >= CHECKS_GRACE_S:
                return ChecksResult("none", [], counts)
        else:
            unreadable += 1
            last_error = _fail_text(out)
            if unreadable >= 3:
                return ChecksResult("error", error=f"cannot read the PR checks: {last_error}")
        left = timeout_s - (gh.now() - started)
        if left <= 0:
            return ChecksResult("timeout", counts=_bucket_counts(checks) if isinstance(checks, list) else {},
                                error=last_error)
        gh.sleep(min(CHECKS_POLL_S, left))


_REVIEW_REQUIRED = re.compile(r"review required|required review|approving review|requires? (?:an? )?approv", re.I)


@_contained(lambda msg: MergeResult(False, reason=msg))
def merge_pr(gh: Gh, repo: str, number: int, sha: str) -> MergeResult:
    out = gh.run(["pr", "merge", str(number), "--repo", repo, "--squash", "--match-head-commit", sha])
    if not _ok(out):
        if _REVIEW_REQUIRED.search(out.output):
            return MergeResult(False, reason="the repo requires an approving review; a person must approve and merge")
        return MergeResult(False, reason=_fail_text(out))
    view = gh.run(["pr", "view", str(number), "--repo", repo, "--json", "mergeCommit", "--jq", ".mergeCommit.oid"])
    return MergeResult(True, sha=_last_line(view.output) if _ok(view) else "")


def _parse_time(text: object) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


def _list_runs(gh: Gh, repo: str, workflow: str, *extra: str) -> list[dict]:
    out = gh.run(["run", "list", "--repo", repo, "--workflow", workflow, *extra])
    runs = _json(out.output) if _ok(out) else _NO_JSON
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


@_contained(lambda msg: DeployResult(False, reason=msg))
def run_deploy(gh: Gh, repo: str, base: str, merge_sha: str, deploy_workflow: str, timeout_s: float) -> DeployResult:
    """Find the deploy workflow, find (or trigger) its run for the merge commit and wait for it to finish."""
    workflow = PurePosixPath(deploy_workflow.strip().replace("\\", "/")).name if deploy_workflow.strip() else ""
    if not workflow:
        listed = gh.run(["workflow", "list", "--repo", repo, "--json", "name,path,state"])
        items = _json(listed.output) if _ok(listed) else _NO_JSON
        if items is _NO_JSON:
            return DeployResult(False, reason=_fail_text(listed) if not _ok(listed) else "could not list workflows")
        candidates = [w for w in items if isinstance(w, dict) and w.get("state") == "active"
                      and "deploy" in f"{w.get('name', '')} {PurePosixPath(str(w.get('path', ''))).name}".lower()]
        if not candidates:
            return DeployResult(False, reason="no deploy workflow found")
        workflow = PurePosixPath(str(candidates[0].get("path") or candidates[0].get("name"))).name

    run: dict | None = None
    triggered = False
    started = gh.now()
    while merge_sha:  # a push to the base branch may already have started it
        runs = _list_runs(gh, repo, workflow, "--commit", merge_sha, "--json", "databaseId,status,conclusion,url,event")
        if runs:
            run = runs[0]
            break
        if gh.now() - started >= RUN_FIND_S:
            break
        gh.sleep(RUN_POLL_S)
    if run is None:
        trigger_time = gh.wall()
        dispatched = gh.run(["workflow", "run", workflow, "--repo", repo, "--ref", base])
        if not _ok(dispatched):
            return DeployResult(False, workflow, True, reason=_fail_text(dispatched))
        triggered = True
        started = gh.now()
        while True:
            candidates = []
            for r in _list_runs(gh, repo, workflow, "--event", "workflow_dispatch", "--branch", base, "--json",
                                "databaseId,status,conclusion,url,createdAt", "--limit", "5"):
                created = _parse_time(r.get("createdAt"))
                if created is not None and created >= trigger_time - CLOCK_SKEW_S:
                    candidates.append((created, r))
            if candidates:
                run = max(candidates, key=lambda c: c[0])[1]
                break
            if gh.now() - started >= RUN_FIND_S:
                return DeployResult(False, workflow, True, reason="the deploy run did not appear after it was triggered")
            gh.sleep(DISPATCH_POLL_S)

    started = gh.now()
    url = str(run.get("url") or "")
    status, conclusion = str(run.get("status") or ""), str(run.get("conclusion") or "")
    while status != "completed":
        left = timeout_s - (gh.now() - started)
        if left <= 0:
            return DeployResult(False, workflow, triggered, "timeout", url,
                                f"the deploy run was still going after {int(timeout_s)}s")
        gh.sleep(min(WATCH_POLL_S, left))
        view = gh.run(["run", "view", str(run["databaseId"]), "--repo", repo, "--json", "status,conclusion,url"])
        data = _json(view.output) if _ok(view) else _NO_JSON  # a failed poll is retried until the timeout
        if isinstance(data, dict):
            status, conclusion = str(data.get("status") or ""), str(data.get("conclusion") or "")
            url = str(data.get("url") or url)
    return DeployResult(conclusion == "success", workflow, triggered, conclusion, url,
                        "" if conclusion == "success" else f"the deploy run ended with {conclusion or 'no conclusion'}")


# ---- the whole delivery ----

def _log_pr(inp: ShipInput, pr: PrResult) -> None:
    fields: dict[str, Any] = {"ok": pr.ok}
    if pr.ok or pr.number:
        fields.update(action=pr.action, number=pr.number, url=pr.url, draft=pr.draft, base=pr.base)
    if pr.error:
        fields["error"] = pr.error
    inp.log.log(AGENT, "pr", **fields)


def _auto_ticket(inp: ShipInput, gh: Gh, repo: str, kind: str, names: list[str], number: int | None,
                 url: str = "") -> None:
    """A failed check or deploy becomes a GitHub issue and a change request (factory/tickets.py; never raises)."""
    from factory.tickets import ticket_failure

    ticket_failure(inp, gh, repo, kind, names, number, url)


def _checks(inp: ShipInput, gh: Gh, repo: str, number: int) -> ChecksResult:
    """Wait for the PR's checks, log them, and ticket a failure."""
    checks = wait_for_checks(gh, repo, number, inp.settings.checks_timeout_s)
    inp.log.log(AGENT, "pr_checks", result=checks.result, failed=checks.failed, counts=checks.counts,
                **({"error": checks.error} if checks.error else {}))
    if checks.result == "failed":
        _auto_ticket(inp, gh, repo, "checks", checks.failed, number)
    return checks


def _watch_for_tickets(inp: ShipInput, gh: Gh, repo: str, number: int) -> None:
    """With `tickets_wait_checks`, the checks are waited for (and a failure ticketed) even when nothing merges."""
    if inp.settings.tickets and inp.settings.tickets_wait_checks:
        _checks(inp, gh, repo, number)


def _merge_path(inp: ShipInput, gh: Gh, repo: str, number: int) -> MergeResult:
    """Gates, then the PR's checks, then the squash merge; each outcome is logged. Not merged: `ok=False`."""
    log = inp.log
    blocked = merge_blockers(inp.verdict, inp.features, inp.build, inp.events)
    if blocked:
        log.log(AGENT, "merge", ok=False, blocked=blocked)
        _watch_for_tickets(inp, gh, repo, number)
        return MergeResult(False, reason="; ".join(blocked))
    checks = _checks(inp, gh, repo, number)
    if checks.result not in ("passed", "none"):
        reason = {"failed": f"checks failed: {', '.join(checks.failed)}",
                  "timeout": "the checks did not finish in time"}.get(checks.result) or checks.error or "checks error"
        log.log(AGENT, "merge", ok=False, reason=reason)
        return MergeResult(False, reason=reason)
    merged = merge_pr(gh, repo, number, inp.pushed_sha)
    log.log(AGENT, "merge", ok=merged.ok, **({"sha": merged.sha} if merged.ok else {"reason": merged.reason}))
    return merged


def deliver(inp: ShipInput, gh: Gh | None = None) -> ShipResult:
    """PR, review comment, then (when asked) checks, merge and deploy. Logs one event per step; never raises."""
    gh = gh or Gh()
    settings, log = inp.settings, inp.log
    result = ShipResult()
    repo = github_repo(inp.url)
    if repo is None:
        log.log(AGENT, "pr", ok=False, skipped=True, reason="the repo URL is not a GitHub URL")
        return result
    try:
        base = choose_base(gh, repo, settings.pr_base, inp.ref)
        if not base.ok:
            log.log(AGENT, "pr", ok=False, error=f"cannot choose the base branch: {base.error}")
            return result
        draft = inp.verdict != "full_green" or (inp.build is not None and inp.build.status == "failed")
        body_file = inp.run_dir / "pr-body.md"
        write_atomic(body_file, _cap_body(inp.body))
        pr = open_pr(gh, repo, inp.branch, base.branch, pr_title(inp.problem, inp.run_id), body_file, draft)
        _log_pr(inp, pr)
        if not pr.ok or pr.number is None:
            if settings.merge:
                log.log(AGENT, "merge", ok=False, reason="no pull request was opened")
            return result
        result.pr_number, result.pr_url = pr.number, pr.url

        if settings.pr_review:
            review_file = inp.run_dir / "pr-review.md"
            write_atomic(review_file, review_body(inp.features, inp.build, inp.events))
            posted = post_review(gh, repo, pr.number, review_file)
            log.log(AGENT, "pr_review", ok=posted.ok, **({"error": posted.error} if posted.error else {}))

        if not settings.merge:
            _watch_for_tickets(inp, gh, repo, pr.number)
            return result
        merged = _merge_path(inp, gh, repo, pr.number)
        result.merged = merged.ok
        if settings.deploy:
            if merged.ok:
                dep = run_deploy(gh, repo, base.branch, merged.sha, settings.deploy_workflow, settings.deploy_timeout_s)
                log.log(AGENT, "deploy", ok=dep.ok, workflow=dep.workflow, triggered=dep.triggered,
                        conclusion=dep.conclusion, url=dep.url, **({"reason": dep.reason} if dep.reason else {}))
                if not dep.ok and dep.conclusion not in ("", "timeout"):  # the deploy ran and its checks failed
                    _auto_ticket(inp, gh, repo, "deploy", [dep.workflow or "deploy"], pr.number, dep.url)
            else:
                log.log(AGENT, "deploy", ok=False, reason="the pull request was not merged")
    except Exception as exc:  # the steps contain their own failures; this is the last line of defence
        try:
            log.log(AGENT, "ship_error", error=_err(f"{type(exc).__name__}: {exc}"))
        except Exception:
            pass
    return result
