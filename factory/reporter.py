"""Status snapshots (`status.json`) and the final `report.md`.

Run as `python -m factory.reporter <run_dir> --interval 60 --runs-root <dir>`: it rewrites
`status.json` in the run dir and `latest-status.json` in the runs root every interval, and
exits after one more write once it sees `run_end`.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from factory.events import RunLog
from factory.usage import is_rate_limited

if TYPE_CHECKING:
    from factory.orchestrator import RunOutcome
    from factory.workspace import RunPaths


def build_status(events: list[dict], now: datetime) -> dict:
    llm_calls = [e for e in events if e.get("kind") == "llm_call"]
    tokens = sum((e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0) for e in llm_calls)
    rate_limited = sum(1 for e in events if is_rate_limited(str(e.get("error") or "")))
    run_end = next((e for e in reversed(events) if e.get("kind") == "run_end"), None)
    run_start = next((e for e in events if e.get("kind") == "run_start"), None)
    loops = [e["loop"] for e in events if isinstance(e.get("loop"), int)]
    elapsed = 0.0
    if events:
        finish = run_end["ts"] if run_end else now.timestamp()
        elapsed = max(0.0, finish - events[0]["ts"])
    last = events[-1] if events else None
    return {
        "run_id": run_start.get("run_id") if run_start else None,
        "stage": last["agent"] if last else None,
        "loop": max(loops) if loops else 0,
        "elapsed_s": round(elapsed),
        "tokens": tokens,
        "llm_calls": len(llm_calls),
        "rate_limited": rate_limited,
        "last_event": {"agent": last["agent"], "kind": last["kind"], "ts": last["ts"]} if last else None,
        "verdict": run_end.get("verdict") if run_end else None,
    }


def _duration(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


def _write_atomic(path: Path, text: str) -> None:
    """Replace `path` in one step so a concurrent reader never sees a half-written file."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # per-process: two writers never share a tmp file
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a reader holds the target open
            time.sleep(0.05 * (attempt + 1))
    tmp.unlink(missing_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_status(run_dir: Path, runs_root: Path) -> dict:
    run_dir = Path(run_dir)
    events = RunLog(run_dir / "events.jsonl").read()
    status = build_status(events, datetime.now(timezone.utc))
    status["run_id"] = status["run_id"] or run_dir.name
    text = json.dumps(status, indent=2)
    _write_atomic(run_dir / "status.json", text)
    Path(runs_root).mkdir(parents=True, exist_ok=True)
    _write_atomic(Path(runs_root) / "latest-status.json", text)
    return status


def _test_quality_lines(events: list[dict]) -> list[str]:
    lines = ["## Test quality", ""]
    for e in events:
        if e.get("kind") == "tests_wrong_reason":
            for test_id, detail in (e.get("tests") or {}).items():
                lines.append(f"- Test Writer attempt {e.get('attempt')}: {test_id}: {detail} (wrong reason, rewritten)")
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
    args = parser.parse_args(argv)
    runs_root = args.runs_root or args.run_dir.parent
    while True:
        try:
            status = write_status(args.run_dir, runs_root)
        except Exception:  # e.g. a transient file lock; try again next interval
            status = {"verdict": None}
        if status["verdict"] is not None:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
