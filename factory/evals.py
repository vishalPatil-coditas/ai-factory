"""Eval runner: runs each eval request through the factory run loop, then scores the result with hidden tests.

The hidden tests are copied into the run copy only AFTER the run (the run's final state is the last
checkpoint) and removed again after scoring, so the pipeline never sees them and the delivered branch is untouched.
Scoring is stack-aware: the profile the run resolved (saved in its state) runs the suite, and the hidden tests are
the test ids that appear once their files are copied in.
"""

import re
import shutil
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from factory.config import Settings
from factory.events import RunLog
from factory.intake import is_url
from factory.runner import RunOutcome, run_problem
from factory.stacks import BUILTIN, StackProfile, count_test_decls, detect_profiles, get_profile, with_test_cmd
from factory.state import FeatureState, load_state
from factory.usage import is_rate_limited, parse_aider_tokens  # noqa: F401 (parse_aider_tokens re-exported)
from factory.verifier import run_tests
from factory.workspace import head, run_paths

EVALS_DIR = Path(__file__).resolve().parent.parent / "evals"

# provider trouble visible in a coder's output tail (Aider hides the HTTP error behind its own messages)
_CODER_INFRA = re.compile(r"rate[ _-]?limit|\b429\b|\b504\b|timeout|request too large|upstream", re.IGNORECASE)


class EvalSpec(BaseModel):
    """Optional per-eval settings from `evals/requests/<stem>.toml`."""

    model_config = ConfigDict(extra="forbid")  # a typo must fail loudly

    repo: str | None = None  # URL or path (relative = to the project root); default settings.target_repo
    ref: str | None = None
    hidden_dest: str = "tests/hidden"  # where the hidden tests are copied for scoring


def load_eval_spec(stem: str) -> EvalSpec:
    path = EVALS_DIR / "requests" / f"{stem}.toml"
    if not path.exists():
        return EvalSpec()
    try:
        return EvalSpec(**tomllib.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:  # tomllib's error and pydantic's are both ValueErrors
        raise ValueError(f"cannot read the eval spec {path}: {exc}") from exc


TOKENS_NOTE = ("tokens = proxy LLM calls (analyst, planner, test writer, reviewer) plus coder tokens parsed "
               "from Aider's 'Tokens:' lines (logged as llm_call events by the Aider coder); OpenHands coder "
               "tokens are not counted")


@dataclass
class EvalRow:
    request: str
    verdict: str
    features_done: int
    features_total: int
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


def _loops(events: list[dict]) -> int:
    """Fix loops over the whole run: per feature, the highest loop of each attempt, summed over attempts.
    Each attempt of a feature starts with a `loop_start` event and numbers its loops from 1 again."""
    total = 0
    current: dict[object, int] = {}  # feature -> highest loop of its current attempt
    for e in events:
        key = e.get("feature")
        if e.get("kind") == "loop_start":
            total += current.pop(key, 0)
        elif isinstance(e.get("loop"), int):
            current[key] = max(current.get(key, 0), e["loop"])
    return total + sum(current.values())


def _feature_counts(features: list[FeatureState]) -> tuple[int, int]:
    return sum(f.status == "done" for f in features), len(features)


def _hidden_files(hidden_dir: Path) -> list[Path]:
    return [f for f in sorted(Path(hidden_dir).rglob("*")) if f.is_file() and "__pycache__" not in f.parts]


def _static_hidden_count(hidden_dir: Path, profile: StackProfile) -> int:
    """Test declarations in the hidden files, counted with the profile's own pattern."""
    total = 0
    for f in _hidden_files(hidden_dir):
        if f.suffix in profile.source_exts:
            total += count_test_decls(profile, f.read_text(encoding="utf-8", errors="replace"))
    return total


class _HiddenCopy:
    """Copies the hidden files into `repo/dest`; `restore` puts the tree back (files that were there come back)."""

    def __init__(self, repo: Path, dest: str, hidden_dir: Path) -> None:
        self.dest = Path(repo) / dest
        self.hidden_dir = Path(hidden_dir)
        self.originals: dict[Path, bytes | None] = {}
        self.new_dirs: list[Path] = []

    def copy(self) -> None:
        missing = [d for d in [self.dest, *self.dest.parents] if not d.exists()]
        self.new_dirs = missing  # deepest first
        for f in _hidden_files(self.hidden_dir):
            target = self.dest / f.relative_to(self.hidden_dir)
            if target not in self.originals:
                self.originals[target] = target.read_bytes() if target.exists() else None
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)

    def restore(self) -> None:
        """Undo the copy. A folder that did not exist is removed whole (a test run may have left caches in it)."""
        if self.dest in self.new_dirs:
            shutil.rmtree(self.dest, ignore_errors=True)
        else:
            for target, original in self.originals.items():
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_bytes(original)
            for d in sorted(self.dest.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
        for d in self.new_dirs:  # deepest first
            if d.exists() and not any(d.iterdir()):
                d.rmdir()


def score_run(outcome: RunOutcome, hidden_dir: Path, settings: Settings, profile: StackProfile,
              hidden_dest: str, request: str | None = None) -> EvalRow:
    """Score a finished run: hidden-test pass counts, whether the rest of the suite is green, usage.

    The suite runs once on the run copy before the hidden files are copied in and once after; the hidden
    tests are the ids that only the second run has. The copied files are removed again, so the run copy
    (and the branch delivered from it) is unchanged.
    """
    repo = outcome.paths.repo
    events = RunLog(outcome.paths.events).read()
    notes = []
    before = run_tests(repo, profile, outcome.paths.run_dir / "junit-eval-before.xml", settings.test_timeout_s)
    if before.crashed:
        notes.append("suite crashed before the hidden tests were added")
    copier = _HiddenCopy(repo, hidden_dest, hidden_dir)
    try:
        copier.copy()
        after = run_tests(repo, profile, outcome.paths.run_dir / "junit-eval.xml", settings.test_timeout_s)
    finally:
        copier.restore()

    hidden_ids = after.ids - before.ids
    hidden_passed = len(after.passed & hidden_ids)
    hidden_total = len(hidden_ids)
    static = _static_hidden_count(hidden_dir, profile)
    if after.crashed:
        hidden_passed, hidden_total = 0, static  # the runner crashed: count the tests from the source
        notes.append("test run crashed during scoring")
    elif static > hidden_total:  # e.g. one suite that does not compile is a single suite-level failure
        hidden_total = static
        notes.append(f"{static} hidden tests counted from the source (some did not run)")
    suite_green = not after.crashed and not (after.failed - hidden_ids)
    tokens, complete = _tokens(events)
    if not complete:
        notes.append("coder tokens unavailable for some calls")
    infra = outcome.verdict in ("error", "no_progress") and _rate_limited(events)
    done, total = _feature_counts(outcome.features)
    return EvalRow(
        request=request or Path(hidden_dir).name, verdict=outcome.verdict, features_done=done, features_total=total,
        hidden_passed=hidden_passed, hidden_total=hidden_total, suite_green=suite_green, loops=_loops(events),
        tokens=tokens, wall_s=_wall_s(events), infra=infra, notes="; ".join(notes),
    )


def _clean(text: str) -> str:
    return text.replace("\n", " ").replace("|", "/")[:300]


def _salvage_outcome(run_id: str, run_dir: Path) -> RunOutcome | None:
    """The outcome of a run that raised: its run copy and state at the last checkpoint, if they exist."""
    repo = run_dir / "repo"
    if not (repo / ".git").exists():
        return None
    try:
        paths = run_paths(run_dir)
        features = load_state(run_dir).features if paths.state.exists() else []
        try:
            sha = head(repo)
        except Exception:
            sha = ""
        return RunOutcome(run_id, "error", sha, features, paths, "")
    except Exception:
        return None


def _error_row(request: str, run_dir: Path, hidden_dir: Path, exc: Exception, profile: StackProfile,
               outcome: RunOutcome | None = None, verdict: str = "error") -> EvalRow:
    """A row for a request that could not be scored; the error goes in notes, verdict is kept as given."""
    events = RunLog(run_dir / "events.jsonl").read()
    tokens, _ = _tokens(events)
    done, total = _feature_counts(outcome.features) if outcome else (0, 0)
    prefix = "scoring failed: " if verdict != "error" else ""
    return EvalRow(
        request=request, verdict=verdict, features_done=done, features_total=total, hidden_passed=0,
        hidden_total=_static_hidden_count(hidden_dir, profile), suite_green=False, loops=_loops(events),
        tokens=tokens, wall_s=_wall_s(events), infra=_rate_limited(events),
        notes=_clean(f"{prefix}{type(exc).__name__}: {exc}"),
    )


def _scoring_profile(run_dir: Path, repo: Path, settings: Settings) -> StackProfile:
    """The stack the run resolved (saved in its state); without one, the configured or detected stack."""
    try:
        profile = load_state(run_dir).profile
    except Exception:
        profile = None
    if profile is not None:
        return profile
    if settings.stack != "auto":
        profile = get_profile(settings.stack)
    else:
        found = detect_profiles(repo) if Path(repo).exists() else []
        profile = found[0] if found else BUILTIN["python-pytest"]
    return with_test_cmd(profile, settings.test_cmd) if settings.test_cmd else profile


def _repo_source(spec: EvalSpec, settings: Settings) -> str:
    """The spec's repo, else `settings.target_repo`. `workspace/...` resolves under `settings.workspace_root`;
    other relative paths are relative to the project root."""
    if spec.repo is None:
        return str(settings.target_repo)
    if is_url(spec.repo) or Path(spec.repo).is_absolute():
        return spec.repo
    parts = Path(spec.repo).parts
    if parts and parts[0] == "workspace":
        return str(Path(settings.workspace_root, *parts[1:]))
    return str(EVALS_DIR.parent / spec.repo)


def format_table(rows: list[EvalRow]) -> str:
    lines = [
        "| request | verdict | features | hidden passed/total | suite green | loops | tokens | wall s | infra | notes |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.request} | {r.verdict} | {r.features_done}/{r.features_total} | {r.hidden_passed}/{r.hidden_total} | "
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
    session = datetime.now()
    report = settings.runs_root / f"evals-{session:%Y%m%d-%H%M%S}.md"  # one file for the whole session

    def write_report() -> None:
        report.write_text("# Eval results\n\n" + format_table(rows), encoding="utf-8", newline="\n")

    try:
        for stem in stems:
            request_path = EVALS_DIR / "requests" / f"{stem}.md"
            hidden_dir = EVALS_DIR / "hidden_tests" / stem
            spec = load_eval_spec(stem)
            run_id = f"eval-{session:%Y%m%d-%H%M%S}-{stem}"
            run_dir = settings.runs_root / run_id
            run_settings = settings.model_copy(deep=True)
            run_settings.ask_questions = False  # nobody is there to answer
            run_settings.approval = "off"  # or to approve a plan
            run_settings.size = "standard"  # scores stay comparable, whatever size factory.toml has
            repo_source = _repo_source(spec, settings)
            outcome, pipeline_exc = None, None
            try:
                outcome = run_problem(request_path, repo_source, run_settings, ref=spec.ref, run_id=run_id,
                                      overrides={"ask_questions": False})
            except Exception as exc:  # one failed request must not stop the others
                pipeline_exc = exc
                outcome = _salvage_outcome(run_id, run_dir)  # score whatever the run copy holds at its checkpoint
            profile = _scoring_profile(run_dir, Path(outcome.paths.repo) if outcome else run_dir / "repo", run_settings)
            if outcome is None:
                row = _error_row(stem, run_dir, hidden_dir, pipeline_exc, profile)
            else:
                try:
                    row = score_run(outcome, hidden_dir, run_settings, profile, spec.hidden_dest, request=stem)
                except Exception as exc:
                    row = _error_row(stem, run_dir, hidden_dir, exc, profile, outcome, verdict=outcome.verdict)
                if pipeline_exc is not None:
                    note = _clean(f"pipeline raised {type(pipeline_exc).__name__}: {pipeline_exc}")
                    row.notes = f"{row.notes}; {note}" if row.notes else note
            rows.append(row)
            write_report()  # keep finished rows even if a later request is interrupted
            print(f"{stem}: {row.verdict}, features {row.features_done}/{row.features_total}, "
                  f"hidden {row.hidden_passed}/{row.hidden_total}", flush=True)
    finally:
        write_report()  # also on KeyboardInterrupt, which propagates after this
    print(f"eval report: {report}")
    return rows
