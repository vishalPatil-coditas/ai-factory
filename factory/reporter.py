"""Status snapshots (`status.json`) and the final `report.md`.

Run as `python -m factory.reporter <run_dir> --interval <s> --runs-root <dir> --team <name> [--export <file>]`:
every interval (`status_interval_s`) it rewrites `status.json` and the slide-20 `status.md` in the run dir,
`latest-status.json` / `latest-status.md` in the runs root, and the optional export file, and exits after
one more write once it sees `run_end`.
"""

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from factory.config import load_settings
from factory.events import QUIET_KINDS, RunLog
from factory.fsutil import write_atomic
from factory.guards import REFUSED
from factory.status_push import push_status
from factory.usage import is_rate_limited

if TYPE_CHECKING:
    from factory.orchestrator import RunOutcome
    from factory.workspace import RunPaths


STATION = {"orchestrator": "build", "stack": "understand", "analyst": "understand", "manager": "understand",
           "planner": "plan", "test_writer": "test", "coder": "build", "verifier": "verify", "reviewer": "review",
           "change_impact": "plan"}
# The orchestrator agent logs these, so the event kind says more than the agent does.
_KIND_STATION = {
    "baseline": "verify", "verify": "verify", "holdout_check": "verify", "checkpoint": "verify", "revert": "verify",
    "review": "review", "review_capped": "review", "review_uncited_dropped": "review",
    "review_partial": "review", "flaky_tests": "verify",
    "destructive_blocked": "verify",
    "tests_written": "test", "tests_wrong_reason": "test", "tests_type_errors": "test", "tests_revised": "test",
}
_TEST_RUN_KINDS = ("baseline", "verify", "holdout_check")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = PROJECT_ROOT / "templates" / "status.md"
RATE_LIMIT_WINDOW_S = 300
FAILED_FEATURE_WINDOW_S = 600
BEFORE_MANAGER_TASK = "0 of ? · understanding the problem"


def _last_index(events: list[dict], kind: str) -> int:
    return next((i for i in range(len(events) - 1, -1, -1) if events[i].get("kind") == kind), -1)


def _features(events: list[dict]) -> list[dict]:
    """`[{id, title, status}]`: pending from the Manager, running from feature_start, final from feature_end. A feature
    that needs others also has `needs` (their ids), and one that was skipped for them has the `reason`."""
    features: dict[str, dict] = {}
    for e in events:
        kind = e.get("kind")
        if kind == "manager":
            features.clear()  # a second plan (changes asked for at the approval step) replaces the first
            for f in e.get("features") or []:
                features.setdefault(f["id"], {"id": f["id"], "title": f.get("title", ""), "status": "pending",
                                              **({"needs": f["needs"]} if f.get("needs") else {})})
        elif kind == "feature_start":
            f = features.setdefault(e["id"], {"id": e["id"], "title": e.get("title", ""), "status": "pending"})
            f["title"] = e.get("title") or f["title"]
            f["status"] = "running"
        elif kind == "feature_end":
            f = features.setdefault(e["id"], {"id": e["id"], "title": "", "status": "pending"})
            f["status"] = e.get("status") or f["status"]
        elif kind == "feature_skipped":
            f = features.setdefault(e["id"], {"id": e["id"], "title": e.get("title", ""), "status": "pending"})
            f["status"], f["reason"] = "skipped", e.get("summary") or ""
        elif kind == "feature_unblocked" and e.get("id") in features:
            features[e["id"]]["status"] = "pending"
            features[e["id"]].pop("reason", None)
    return list(features.values())


def _last_test_run(events: list[dict]) -> tuple[int | None, int | None]:
    for e in reversed(events):
        if e.get("kind") in _TEST_RUN_KINDS and not e.get("crashed"):
            passed, failed = e.get("passed"), e.get("failed")
            if isinstance(passed, int) and isinstance(failed, int):
                total = e.get("total")
                return passed, total if isinstance(total, int) else passed + failed
    return None, None


def _station(events: list[dict], ended: bool) -> str:
    if ended:
        return "done"
    if not events:
        return "understand"
    last = events[-1]
    return _KIND_STATION.get(last.get("kind")) or STATION.get(last.get("agent"), "build")


def _open_questions(events: list[dict], run_end_idx: int) -> list[dict]:
    wait_idx = _last_index(events, "questions_wait")
    if wait_idx < 0 or wait_idx < _last_index(events, "questions_done") or wait_idx < run_end_idx:
        return []
    wait = events[wait_idx]
    return [{"id": q, "deadline_ts": wait.get("deadline_ts")} for q in wait.get("ids") or []]


def _open_approval(events: list[dict], run_end_idx: int) -> dict | None:
    """The plan a person has to decide on right now; None when the run is not waiting for that."""
    wait_idx = _last_index(events, "approval_wait")
    if wait_idx < max(0, run_end_idx, _last_index(events, "approval_done"), _last_index(events, "run_resume")):
        return None
    if wait_idx < 0:
        return None
    asked = events[_last_index(events, "approval_requested")]
    return {"digest": events[wait_idx].get("digest"), "round": asked.get("round"),
            "deadline_ts": events[wait_idx].get("deadline_ts")}


def _minutes_left(deadline: object, now_ts: float) -> str:
    return f", {max(0, math.ceil((deadline - now_ts) / 60))}m left" if isinstance(deadline, (int, float)) else ""


def _one_line(text: object, limit: int = 200) -> str:
    return " ".join(str(text).split())[:limit]


def _stuck_on(events: list[dict], now_ts: float, questions: list[dict], run_end: dict | None,
              approval: dict | None = None) -> str:
    if questions:
        left = _minutes_left(questions[0].get("deadline_ts"), now_ts)
        return f"waiting for answers ({', '.join(q['id'] for q in questions)}){left}"
    if approval:
        return f"waiting for approval of the plan{_minutes_left(approval.get('deadline_ts'), now_ts)}"
    if any(is_rate_limited(str(e.get("error") or "")) and e["ts"] >= now_ts - RATE_LIMIT_WINDOW_S for e in events):
        return "rate limited by the model provider"
    failed = next((e for e in reversed(events) if e.get("kind") == "feature_end" and e.get("status") == "failed"), None)
    if failed and failed["ts"] >= now_ts - FAILED_FEATURE_WINDOW_S:
        skipped = [f["id"] for f in _features(events) if f["status"] == "skipped"]
        return (f"feature {failed.get('id')} failed: {_one_line(failed.get('summary') or 'no summary')}"
                + (f"; {', '.join(skipped)} skipped" if skipped else ""))
    if run_end and run_end.get("error"):
        return f"error: {_one_line(run_end['error'])}"
    return "nothing"


def human_input(events: list[dict]) -> dict:
    """What people did during the run: answered questions, resumes, decisions on plans, and questions left to their
    default. `decisions` is there only when a run had the approval step."""
    answered: list[str] = []
    defaulted = 0
    for e in events:
        if e.get("kind") == "questions_done":
            answered += [str(i) for i in e.get("answered") or []]
            defaulted += len(e.get("defaulted") or [])
        elif e.get("kind") == "questions_skipped":
            defaulted += len(e.get("ids") or [])
    resumes = sum(1 for e in events if e.get("kind") == "run_resume")
    decisions = sum(1 for e in events if e.get("kind") == "approval_done" and e.get("action") in ("approve", "change"))
    return {"answered": answered, "defaulted": defaulted, "resumes": resumes,
            **({"decisions": decisions} if decisions else {})}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def human_input_line(info: dict) -> str:
    answered, resumes, defaulted = info.get("answered") or [], info.get("resumes", 0), info.get("defaulted", 0)
    done = []
    if answered:
        done.append(f"{_plural(len(answered), 'question')} answered ({', '.join(answered)})")
    if resumes:
        done.append(_plural(resumes, "resume"))
    if decisions := info.get("decisions", 0):
        done.append(f"{_plural(decisions, 'decision')} on plans")
    text = ", ".join(done) if done else ("none" if not defaulted else "no answers or resumes")
    if defaulted:
        text += f"; {_plural(defaulted, 'question')} used {'its' if defaulted == 1 else 'their'} default assumption"
    return f"Human input: {text}"


_DELIVERY_KINDS = ("build_check", "pr", "pr_review", "pr_checks", "merge", "deploy", "push_main")
_DELIVERY_KEYS = ("build", "pr", "pr_review", "checks", "merge", "deploy", "push_main")
_META_FIELDS = ("ts", "agent", "kind", "feature")


def _count(events: list[dict], kind: str) -> int:
    return sum(1 for e in events if e.get("kind") == kind)


def guardrails(events: list[dict]) -> dict:
    """What every gate did this run, in one place: blocked (reverted, never committed), waived, skipped."""
    reverts: dict[str, int] = {}
    for e in events:
        if e.get("kind") == "revert":
            reason = str(e.get("reason") or "unknown")
            reverts[reason] = reverts.get(reason, 0) + 1
    destructive = [h for e in events if e.get("kind") == "destructive_blocked" for h in e.get("hits") or []]
    refused = sum(1 for e in events if e.get("kind") in ("stack_try", "build_check")
                  and REFUSED in str(e.get("reason") or e.get("tail") or ""))
    holdout = [e for e in events if e.get("kind") == "holdout_check"]
    env = next((e for e in reversed(events) if e.get("kind") == "env_guard"), None)
    return {
        "destructive": {"blocked": _count(events, "destructive_blocked"), "hits": destructive[-20:],
                        "commands_refused": refused},
        "secrets": {"blocked": _count(events, "secrets_found")},
        "standards": {"blocked": _count(events, "standards_found"), "waived": _count(events, "standards_waived")},
        "security": {"blocked": _count(events, "security_found"), "waived": _count(events, "security_waived"),
                     "advisory": _count(events, "security_advisory"),
                     "skipped": sorted({str(e.get("tool")) for e in events if e.get("kind") == "security_skipped"})},
        "tests": {"protected_files": reverts.get("protected_violation", 0),
                  "regressions": reverts.get("regression", 0),
                  "holdout_failed": sum(1 for e in holdout if e.get("failed") or e.get("crashed")),
                  "holdout_checks": len(holdout)},
        "reviewer": {"reviews": _count(events, "review"),
                     "rejections": sum(1 for e in events if e.get("kind") == "review" and e.get("approved") is False),
                     "uncited_dropped": sum(len(e.get("dropped") or []) for e in events
                                            if e.get("kind") == "review_uncited_dropped"),
                     "capped": _count(events, "review_capped"), "unavailable": _count(events, "review_unavailable")},
        "env": {"removed": (env or {}).get("removed") or [], "kept": (env or {}).get("kept") or []},
        "reverts": reverts,
    }


def usage_by_agent(events: list[dict]) -> dict[str, dict]:
    """Per agent: model calls, failed calls, tokens and seconds spent waiting for the model.

    `seconds` is None when no call carried a latency (Aider reports tokens, not time).
    """
    usage: dict[str, dict] = {}
    for e in events:
        if e.get("kind") != "llm_call":
            continue
        row = usage.setdefault(str(e.get("agent") or "?"), {"calls": 0, "failed": 0, "tokens": 0, "seconds": None})
        row["calls"] += 1
        row["failed"] += e.get("ok") is False
        row["tokens"] += (e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0)
        if e.get("latency_s") is not None:
            row["seconds"] = round((row["seconds"] or 0.0) + e["latency_s"], 2)
    return dict(sorted(usage.items(), key=lambda item: -item[1]["tokens"]))


def delivery_info(events: list[dict]) -> dict:
    """The last event of each delivery step (build check, PR, review comment, checks, merge, deploy), without the
    event bookkeeping fields; None for a step that never ran."""
    info: dict = {}
    for key, kind in zip(_DELIVERY_KEYS, _DELIVERY_KINDS):
        last = next((e for e in reversed(events) if e.get("kind") == kind), None)
        info[key] = {k: v for k, v in last.items() if k not in _META_FIELDS} if last else None
    return info


def build_line(status: str, cmd: list[str] | None, note: str = "") -> str:
    if status == "not_checked":
        return f"Build: not checked ({note})" if note else "Build: not checked"
    return f"Build: {status} ({' '.join(cmd or [])})"


def _reasons(step: dict) -> str:
    blocked = step.get("blocked")
    if blocked:
        return "; ".join(str(b) for b in blocked)
    return str(step.get("reason") or step.get("error") or step.get("conclusion") or "unknown reason")


def delivery_lines(info: dict) -> list[str]:
    """Human-readable lines for `delivery_info`: build, PR, review comment, checks, merge, deploy."""
    build, pr, review, checks = info.get("build"), info.get("pr"), info.get("pr_review"), info.get("checks")
    merge, deploy = info.get("merge"), info.get("deploy")
    lines = [build_line(build.get("status") or "not_checked", build.get("cmd"),
                        build.get("tail") or "" if build.get("status") == "not_checked" else "")
             if build else "Build: not run"]
    if not pr:
        lines.append("PR: none")
    elif pr.get("skipped"):
        lines.append(f"PR: skipped ({pr.get('reason') or 'no reason given'})")
    elif pr.get("ok"):
        lines.append(f"PR: {pr.get('url') or '#' + str(pr.get('number'))}" + (" (draft)" if pr.get("draft") else ""))
    else:
        lines.append(f"PR: failed ({pr.get('error') or 'unknown error'})")
    if not review:
        lines.append("Review comment: not posted")
    else:
        lines.append("Review comment: posted" if review.get("ok") else f"Review comment: failed ({review.get('error')})")
    if not checks:
        lines.append("Checks: not checked")
    else:
        result = checks.get("result") or "unknown"
        failed = checks.get("failed") or []
        lines.append(f"Checks: {result} ({', '.join(failed)})" if result == "failed" and failed else f"Checks: {result}")
    if not merge:
        lines.append("Merge: off")
    elif merge.get("ok"):
        lines.append(f"Merge: merged {str(merge.get('sha') or '')[:7]}".rstrip())
    else:
        lines.append(f"Merge: not merged: {_reasons(merge)}")
    if not deploy:
        lines.append("Deploy: off")
    elif deploy.get("ok"):
        lines.append(f"Deploy: success {deploy.get('url') or ''}".rstrip())
    else:
        lines.append(f"Deploy: failed: {_reasons(deploy)}")
    main = info.get("push_main")
    if main:  # push_target = "main": the PR lines above are "none" / "off"
        target = main.get("target") or "main"
        lines.append(f"Main: pushed {str(main.get('sha') or '')[:7]} to {target}" if main.get("ok")
                     else f"Main: not pushed to {target}: {_reasons(main)}")
    return lines


def build_status(events: list[dict], now: datetime, commits: int | None = None,
                 prices_per_mtok: dict[str, float] | None = None) -> dict:
    prices = prices_per_mtok or {}
    events = [e for e in events if e.get("kind") not in QUIET_KINDS]  # exports are not progress
    llm_calls = [e for e in events if e.get("kind") == "llm_call"]
    tokens = sum((e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0) for e in llm_calls)
    cost = sum(((e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0)) * prices.get(e.get("alias"), 0.0)
               for e in llm_calls) / 1_000_000
    rate_limited = sum(1 for e in events if is_rate_limited(str(e.get("error") or "")))
    # A run_end followed by a run_resume is over no longer.
    run_end_idx = _last_index(events, "run_end")
    if run_end_idx < _last_index(events, "run_resume"):
        run_end_idx = -1
    run_end = events[run_end_idx] if run_end_idx >= 0 else None
    run_start = next((e for e in events if e.get("kind") == "run_start"), None)
    loops = [e["loop"] for e in events if isinstance(e.get("loop"), int)]
    elapsed = 0.0
    if events:
        finish = run_end["ts"] if run_end else now.timestamp()
        elapsed = max(0.0, finish - events[0]["ts"])
    last = events[-1] if events else None
    features = _features(events)
    manager = next((e for e in reversed(events) if e.get("kind") == "manager"), None)
    feature_start = next((e for e in reversed(events) if e.get("kind") == "feature_start"), None)
    task_total = len(manager["features"]) if manager else (feature_start.get("total") if feature_start else None)
    if run_end and task_total is None:
        task_total = run_end.get("features_total")
    passed, total = _last_test_run(events)
    questions = _open_questions(events, run_end_idx)
    approval = _open_approval(events, run_end_idx)
    budget = next((e for e in reversed(events) if e.get("kind") == "budget"), None)  # the latest start or resume
    return {
        "run_id": run_start.get("run_id") if run_start else None,
        "team": run_start.get("team") if run_start else None,
        "stage": last["agent"] if last else None,
        "loop": max(loops) if loops else 0,
        "elapsed_s": round(elapsed),
        "deadline_ts": budget.get("deadline_ts") if budget else None,
        "tokens": tokens,
        "llm_calls": len(llm_calls),
        "rate_limited": rate_limited,
        "last_event": {"agent": last["agent"], "kind": last["kind"], "ts": last["ts"]} if last else None,
        "verdict": run_end.get("verdict") if run_end else None,
        "task_index": feature_start.get("index", 0) if feature_start else 0,
        "task_total": task_total,
        "task_title": feature_start.get("title") if feature_start else None,
        "features_done": (run_end or {}).get("features_done", sum(f["status"] == "done" for f in features)),
        "station": _station(events, run_end is not None),
        "tests_passed": passed,
        "tests_total": total,
        "commits": commits,
        "cost_usd": round(cost, 4),
        "stuck_on": _stuck_on(events, now.timestamp(), questions, run_end, approval),
        "features": features,
        "questions": questions,
        "approval": approval,
        "delivery_branch": run_end.get("delivery_branch") if run_end else None,
        "human_input": human_input(events),
        "delivery": delivery_info(events),
        "guardrails": guardrails(events),
        "usage_by_agent": usage_by_agent(events),
    }


def _task_line(status: dict) -> str:
    total = status.get("task_total")
    if status.get("verdict") is not None:
        return f"{status.get('features_done', 0)} of {'?' if total is None else total} done"
    if total is None:
        return BEFORE_MANAGER_TASK
    return f"{status.get('task_index') or 0} of {total} · {status.get('task_title') or 'starting'}"


def render_status_md(status: dict, template: str, team: str, local_time: str) -> str:
    tests = ("not run yet" if status.get("tests_total") is None
             else f"{status['tests_passed']} of {status['tests_total']} passing")
    commits = "unknown" if status.get("commits") is None else f"{status['commits']} so far"
    return template.format(
        team=team, time=local_time, task=_task_line(status), station=status.get("station") or "understand",
        tests=tests, commits=commits, cost=f"${status.get('cost_usd', 0):.2f} so far · {status.get('tokens', 0)} tokens",
        stuck=status.get("stuck_on") or "nothing",
    )


def count_commits(repo: Path, start_sha: str) -> int | None:
    """Commits in `repo` since `start_sha` (`git rev-list --count start..HEAD`); None when git cannot say."""
    git = shutil.which("git")
    if not git or not start_sha:
        return None
    try:
        result = subprocess.run([git, "rev-list", "--count", f"{start_sha}..HEAD"], cwd=repo, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=30)
        return int(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _duration(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


def write_status(run_dir: Path, runs_root: Path, team: str = "promptstorm", export_path: Path | None = None,
                 prices_per_mtok: dict[str, float] | None = None, log: RunLog | None = None) -> dict:
    """Rewrite status.json and status.md (run dir and runs root, plus the export). With `log`, each write is logged
    as a `status_write` event: the trail's activity on the control screen, never counted as progress."""
    run_dir = Path(run_dir)
    runs_root = Path(runs_root)
    events = RunLog(run_dir / "events.jsonl").read()
    run_start = next((e for e in events if e.get("kind") == "run_start"), None)
    commits = count_commits(run_dir / "repo", run_start.get("pristine_sha") or "") if run_start else None
    now = datetime.now(timezone.utc)
    status = build_status(events, now, commits, prices_per_mtok)
    status["run_id"] = status["run_id"] or run_dir.name
    status["team"] = team
    text = json.dumps(status, indent=2)
    write_atomic(run_dir / "status.json", text)
    runs_root.mkdir(parents=True, exist_ok=True)
    write_atomic(runs_root / "latest-status.json", text)
    files = ["status.json"]
    try:  # the slide-20 text is best effort: it never stops status.json
        md = render_status_md(status, TEMPLATE_PATH.read_text(encoding="utf-8"), team,
                              now.astimezone().strftime("%H:%M"))
        write_atomic(run_dir / "status.md", md)
        write_atomic(runs_root / "latest-status.md", md)
        files.append("status.md")
        if export_path:
            try:
                Path(export_path).parent.mkdir(parents=True, exist_ok=True)
                write_atomic(Path(export_path), md)
                files.append(Path(export_path).name)
            except OSError as exc:
                print(f"status export failed: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"status.md failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    if log is not None:
        try:  # the trail's activity line; it never costs the write
            log.log("reporter", "status_write", files=files, features_done=status.get("features_done"),
                    tests=f"{status.get('tests_passed') or 0} of {status.get('tests_total') or 0}")
        except Exception:
            pass
    return status


def _test_quality_lines(events: list[dict]) -> list[str]:
    lines = ["## Test quality", ""]
    for e in events:
        if e.get("kind") == "tests_wrong_reason":
            for test_id, detail in (e.get("tests") or {}).items():
                lines.append(f"- Test Writer attempt {e.get('attempt')}: {test_id}: {detail} (wrong reason, rewritten)")
        if e.get("kind") == "tests_type_errors":
            for error in e.get("errors") or []:
                lines.append(f"- Test Writer attempt {e.get('attempt')}: {error} (type check, rewritten)")
    revised = next((e for e in events if e.get("kind") == "tests_revised"), None)
    rejected = next((e for e in events if e.get("kind") == "tests_revision_rejected"), None)
    if revised:
        lines.append(f"Mid-run test revision: yes (after loop {revised.get('loop')}; "
                     f"{revised.get('new_passed')} new test(s) passing)")
    elif rejected:
        lines.append(f"Mid-run test revision: rejected after loop {rejected.get('loop')} ({rejected.get('reason')})")
    else:
        lines.append("Mid-run test revision: no")
    return [*lines, ""]


def write_report(paths: "RunPaths", outcome: "RunOutcome", events: list[dict]) -> None:
    status = build_status(events, datetime.now(timezone.utc))
    approved = {True: "yes", False: "no", None: "no (never reached review)"}[outcome.reviewer_approved]
    lines = [
        f"# Run report: {outcome.run_id}",
        "",
        f"Verdict: {outcome.verdict}",
        f"Loops: {outcome.loops}",
        f"New tests passed: {outcome.new_tests_passed}/{outcome.new_tests_total}",
        f"Reviewer approved: {approved}",
        f"Final commit: {outcome.final_sha or 'n/a'}",
        "",
    ]
    warnings = []
    if outcome.new_tests_total == 0:
        warnings.append("WARNING: no valid new tests (the Test Writer produced no valid tests), "
                        "so green proves nothing about the new feature")
    suite_green = any(
        e.get("kind") == "verify" and e.get("failed") == 0 and not e.get("crashed") for e in events
    )
    if suite_green and outcome.reviewer_approved is not True:
        warnings.append("WARNING: tests were green but the reviewer never approved")
    lines += [*warnings, *([""] if warnings else [])]
    lines += [
        "## Usage",
        "",
        f"Total tokens: {status['tokens']}",
        f"LLM calls: {status['llm_calls']}",
        f"Rate limited (429): {status['rate_limited']}",
        f"Wall time: {_duration(status['elapsed_s'])}",
        "",
    ]
    if paths.plan.exists():
        plan = json.loads(paths.plan.read_text(encoding="utf-8"))
        lines += ["## Plan", "", plan.get("summary", ""), "", "Assumptions:"]
        lines += [f"- {a}" for a in plan.get("assumptions", [])] or ["- (none)"]
        lines.append("")
    lines += _test_quality_lines(events)
    last_verify = next((e for e in reversed(events) if e.get("kind") == "verify"), None)
    failing = (last_verify or {}).get("failed_ids") or []
    if failing:
        lines += ["## Failing tests (last verify)", "", *[f"- {t}" for t in failing], ""]
    paths.report.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory.reporter")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--runs-root", type=Path, default=None)
    parser.add_argument("--team", default="promptstorm")
    parser.add_argument("--export", type=Path, default=None)
    args = parser.parse_args(argv)
    runs_root = args.runs_root or args.run_dir.parent
    try:
        settings = load_settings(PROJECT_ROOT / "factory.toml")
        prices = settings.prices_per_mtok
    except Exception:  # prices only turn tokens into dollars; free models cost 0 without them
        settings, prices = None, {}
    log = RunLog(args.run_dir / "events.jsonl")
    while True:
        try:
            status = write_status(args.run_dir, runs_root, args.team, args.export, prices, log)
        except Exception:  # e.g. a transient file lock; try again next interval
            status = None
        if status is not None and status["verdict"] is not None:
            return 0  # the run sends the final status itself
        if status is not None and settings is not None:
            push_status(status, args.run_dir, settings, log)  # never raises; queues when offline
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
