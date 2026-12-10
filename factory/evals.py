"""Eval runner: runs each eval request through the pipeline, then scores the result with hidden tests.

The hidden tests are copied into the run copy only AFTER the run (the run's final state is the last
checkpoint), and are never committed, so the pipeline never sees them.
"""

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from factory.config import Settings
from factory.events import RunLog
from factory.orchestrator import RunOutcome, _error_outcome, _stopgap_profile
from factory.usage import is_rate_limited, parse_aider_tokens  # noqa: F401 (parse_aider_tokens re-exported)
from factory.verifier import run_tests
from factory.workspace import RunPaths, new_run_id

EVALS_DIR = Path(__file__).resolve().parent.parent / "evals"
HIDDEN_PREFIX = "tests.hidden."  # junit classname prefix of tests under tests/hidden/

# provider trouble visible in a coder's output tail (Aider hides the HTTP error behind its own messages)
_CODER_INFRA = re.compile(r"rate[ _-]?limit|\b429\b|\b504\b|timeout|request too large|upstream", re.IGNORECASE)

def run_pipeline(*args, **kwargs):
    """Removed with the trial's single-request pipeline; the v2 run arrives in Task 15."""
    raise NotImplementedError("run_pipeline was replaced by orchestrator.run_feature; the v2 run arrives in Task 15")


TOKENS_NOTE = ("tokens = proxy LLM calls (analyst, planner, test writer, reviewer) plus coder tokens parsed "
               "from Aider's 'Tokens:' lines (logged as llm_call events by the Aider coder); OpenHands coder "
               "tokens are not counted")


@dataclass
class EvalRow:
    request: str
    verdict: str
    hidden_passed: int
    hidden_total: int
    suite_green: bool
    loops: int
    tokens: int
    wall_s: float
    infra: bool
    notes: str = ""


def _tokens(events: list[dict]) -> tuple[int, bool]:
    """(total tokens, whether every coder call has token counts).

    Proxy calls and Aider's own usage are both `llm_call` events (the AiderCoder logs one per coder call
    from Aider's 'Tokens:' lines), so summing them counts each call once.
    """
    llm_calls = [e for e in events if e.get("kind") == "llm_call"]
    total = sum((e.get("prompt_tokens") or 0) + (e.get("completion_tokens") or 0) for e in llm_calls)
    coder_calls = sum(1 for e in events if e.get("agent") == "coder" and e.get("kind") == "coder")
    counted = sum(1 for e in llm_calls if e.get("agent") == "coder"
                  and (e.get("prompt_tokens") or e.get("completion_tokens")))
    return total, counted >= coder_calls


def _wall_s(events: list[dict]) -> float:
    start = next((e["ts"] for e in events if e.get("kind") == "run_start"), None)
    end = next((e["ts"] for e in reversed(events) if e.get("kind") == "run_end"), None)
    return round(end - start, 1) if start is not None and end is not None else 0.0


def _rate_limited(events: list[dict]) -> bool:
    """Infra trouble: 429s / rate limits in errors, or coder calls that timed out or show provider errors."""
    return any(
        is_rate_limited(str(e.get("error") or ""))
        or (e.get("kind") == "coder" and (e.get("timed_out") is True or _CODER_INFRA.search(str(e.get("log_tail") or ""))))
        for e in events
    )


def _static_hidden_count(hidden_dir: Path) -> int:
    return sum(len(re.findall(r"^\s*def test_\w+\(", f.read_text(encoding="utf-8"), re.M))
               for f in Path(hidden_dir).glob("test_*.py"))


def score_run(outcome: RunOutcome, hidden_dir: Path, settings: Settings, request: str | None = None) -> EvalRow:
    """Score a finished run: hidden-test pass counts, whether the rest of the suite is green, usage."""
    repo = outcome.paths.repo
    events = RunLog(outcome.paths.events).read()
    dest = repo / "tests" / "hidden"
    dest.mkdir(parents=True, exist_ok=True)
    for f in Path(hidden_dir).glob("*.py"):
        shutil.copy2(f, dest / f.name)
    result = run_tests(repo, _stopgap_profile(settings), outcome.paths.run_dir / "junit-eval.xml", settings.test_timeout_s)

    def is_hidden(test_id: str) -> bool:
        return test_id.split("::", 1)[0].startswith(HIDDEN_PREFIX)

    hidden_passed = sum(1 for i in result.passed if is_hidden(i))
    hidden_failed = sum(1 for i in result.failed if is_hidden(i))
    hidden_total = hidden_passed + hidden_failed
    notes = []
    if result.crashed:
        hidden_total = _static_hidden_count(hidden_dir)  # pytest crashed: count the tests from the source
        notes.append("pytest crashed during scoring")
    suite_green = not result.crashed and not any(not is_hidden(i) for i in result.failed)
    tokens, complete = _tokens(events)
    if not complete:
        notes.append("coder tokens unavailable for some calls")
    infra = outcome.verdict in ("error", "no_progress") and _rate_limited(events)
    return EvalRow(
        request=request or Path(hidden_dir).name, verdict=outcome.verdict, hidden_passed=hidden_passed,
        hidden_total=hidden_total, suite_green=suite_green, loops=outcome.loops, tokens=tokens,
        wall_s=_wall_s(events), infra=infra, notes="; ".join(notes),
    )


def _clean(text: str) -> str:
    return text.replace("\n", " ").replace("|", "/")[:300]


def _error_row(request: str, run_dir: Path, hidden_dir: Path, exc: Exception, verdict: str = "error",
               loops: int | None = None) -> EvalRow:
    """A row for a request that could not be scored; the error goes in notes, verdict is kept as given."""
    events = RunLog(run_dir / "events.jsonl").read()
    if loops is None:
        loops = max((e["loop"] for e in events if isinstance(e.get("loop"), int)), default=0)
    tokens, _ = _tokens(events)
    prefix = "scoring failed: " if verdict != "error" else ""
    return EvalRow(
        request=request, verdict=verdict, hidden_passed=0, hidden_total=_static_hidden_count(hidden_dir),
        suite_green=False, loops=loops, tokens=tokens, wall_s=_wall_s(events), infra=_rate_limited(events),
        notes=_clean(f"{prefix}{type(exc).__name__}: {exc}"),
    )


def _salvage_outcome(run_id: str, run_dir: Path) -> RunOutcome | None:
    """The outcome of a run whose pipeline raised: its run copy at the last checkpoint, if it exists."""
    repo = run_dir / "repo"
    if not (repo / ".git").exists():
        return None
    paths = RunPaths(run_dir=run_dir, repo=repo, events=run_dir / "events.jsonl", status=run_dir / "status.json",
                     report=run_dir / "report.md", plan=run_dir / "plan.json", context=run_dir / "CONTEXT.md")
    try:
        return _error_outcome(run_id, paths, RunLog(paths.events).read())
    except Exception:
        return None


def format_table(rows: list[EvalRow]) -> str:
    lines = [
        "| request | verdict | hidden passed/total | suite green | loops | tokens | wall s | infra | notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.request} | {r.verdict} | {r.hidden_passed}/{r.hidden_total} | "
            f"{'yes' if r.suite_green else 'no'} | {r.loops} | {r.tokens} | {r.wall_s:g} | "
            f"{'yes' if r.infra else 'no'} | {r.notes} |"
        )
    passed, total = sum(r.hidden_passed for r in rows), sum(r.hidden_total for r in rows)
    rate = f"{100 * passed / total:.0f}%" if total else "n/a"
    lines += ["", f"Totals: {passed}/{total} hidden tests passed ({rate} hidden pass rate overall).", "",
              TOKENS_NOTE, ""]
    return "\n".join(lines)


def run_evals(settings: Settings, only: list[str] | None = None) -> list[EvalRow]:
    """Run the eval requests one at a time and write `runs_root/evals-<timestamp>.md`."""
    stems = sorted(p.stem for p in (EVALS_DIR / "requests").glob("*.md"))
    if only:
        unknown = sorted(set(only) - set(stems))
        if unknown:
            raise ValueError(f"unknown eval request(s): {', '.join(unknown)}; available: {', '.join(stems)}")
        stems = [s for s in stems if s in only]
    rows: list[EvalRow] = []
    settings.runs_root.mkdir(parents=True, exist_ok=True)
    report = settings.runs_root / f"evals-{datetime.now():%Y%m%d-%H%M%S}.md"  # one file for the whole session

    def write_report() -> None:
        report.write_text("# Eval results\n\n" + format_table(rows), encoding="utf-8", newline="\n")

    try:
        for stem in stems:
            request_path = EVALS_DIR / "requests" / f"{stem}.md"
            hidden_dir = EVALS_DIR / "hidden_tests" / stem
            run_id = new_run_id(request_path)
            run_dir = settings.runs_root / run_id
            outcome, pipeline_exc = None, None
            try:
                outcome = run_pipeline(request_path, settings, run_id=run_id)
            except Exception as exc:  # one failed request must not stop the others
                pipeline_exc = exc
                outcome = _salvage_outcome(run_id, run_dir)  # score whatever the run copy holds at its checkpoint
            if outcome is None:
                row = _error_row(stem, run_dir, hidden_dir, pipeline_exc)
            else:
                try:
                    row = score_run(outcome, hidden_dir, settings, request=stem)
                except Exception as exc:
                    row = _error_row(stem, run_dir, hidden_dir, exc, verdict=outcome.verdict, loops=outcome.loops)
                if pipeline_exc is not None:
                    note = _clean(f"pipeline raised {type(pipeline_exc).__name__}: {pipeline_exc}")
                    row.notes = f"{row.notes}; {note}" if row.notes else note
            rows.append(row)
            write_report()  # keep finished rows even if a later request is interrupted
            print(f"{stem}: {row.verdict}, hidden {row.hidden_passed}/{row.hidden_total}", flush=True)
    finally:
        write_report()  # also on KeyboardInterrupt, which propagates after this
    print(f"eval report: {report}")
    return rows
