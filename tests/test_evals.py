import json
from pathlib import Path

import pytest

from factory import cli, evals
from factory.config import Settings
from factory.events import RunLog
from factory.evals import EvalRow, EvalSpec, load_eval_spec, parse_aider_tokens, run_evals, score_run
from factory.runner import RunOutcome
from factory.stacks import BUILTIN, StackProfile
from factory.state import FeatureState, RunState, save_state
from factory.verifier import TestResult
from factory.workspace import create_run

HIDDEN_TESTS = (
    "import calc\n\n\n"
    "def test_hidden_mul():\n    assert calc.mul(2, 3) == 6\n\n\n"
    "def test_hidden_mul_zero():\n    assert calc.mul(2, 3) == 7\n"  # deliberately failing
)


def hidden_dir(tmp_path: Path, name: str = "hidden") -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "test_hidden_mul.py").write_text(HIDDEN_TESTS, encoding="utf-8")
    return d


PROFILE = BUILTIN["python-pytest"]


def finished_run(mini_repo: Path, tmp_path: Path, run_id: str = "r1", verdict: str = "full_green",
                 features: tuple[str, ...] = ("done", "done")) -> tuple[RunOutcome, Settings]:
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)
    paths = create_run(mini_repo, settings.runs_root, run_id)
    (paths.repo / "calc.py").write_text(
        "def add(a, b): return a + b\ndef mul(a, b): return a * b\n", encoding="utf-8", newline="\n"
    )
    states = [FeatureState(id=f"f{i}", title=f"feature {i}", status=status) for i, status in enumerate(features, 1)]
    state = RunState(run_id=run_id, problem_path="p.md", repo_source=str(mini_repo), pristine=str(mini_repo),
                     url=None, ref=None, profile=PROFILE, features=states, verdict=verdict)
    save_state(paths.run_dir, state)
    return RunOutcome(run_id, verdict, "abc", states, paths, ""), settings


def score(outcome, hidden, settings, request=None, profile=PROFILE, hidden_dest="tests/hidden"):
    return score_run(outcome, hidden, settings, profile, hidden_dest, request)


def test_score_run_counts_hidden(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    row = score(outcome, hidden_dir(tmp_path), settings)
    assert (row.hidden_passed, row.hidden_total) == (1, 2)
    assert row.suite_green is True  # the 2 original tests still pass; only hidden tests fail
    assert row.verdict == "full_green" and (row.features_done, row.features_total) == (2, 2)
    assert not (outcome.paths.repo / "tests" / "hidden").exists()  # scoring leaves the run copy as it found it


def test_score_run_suite_not_green_when_old_test_fails(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    (outcome.paths.repo / "calc.py").write_text("def add(a, b): return 0\ndef mul(a, b): return a * b\n", encoding="utf-8")  # add regressed
    row = score(outcome, hidden_dir(tmp_path), settings)
    assert row.suite_green is False
    assert row.hidden_passed == 1


def test_score_run_reads_usage_and_infra_from_events(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="no_progress")
    log = RunLog(outcome.paths.events)
    log.log("orchestrator", "run_start", run_id="r1")
    log.log("planner", "llm_call", prompt_tokens=100, completion_tokens=20, ok=True)
    log.log("planner", "llm_call", ok=False, error="Error code: 429 - Too Many Requests")
    log.log("coder", "llm_call", alias="coder", prompt_tokens=2300, completion_tokens=500, ok=True)
    log.log("coder", "coder", coder="aider", log_tail="Tokens: 2.3k sent, 500 received.\n")
    log.log("orchestrator", "run_end", verdict="no_progress")
    row = score(outcome, hidden_dir(tmp_path), settings)
    assert row.tokens == 120 + 2300 + 500  # the coder's tokens are counted once, not again from its log tail
    assert "coder tokens unavailable" not in row.notes
    assert row.infra is True
    assert row.wall_s >= 0


def test_infra_needs_an_errored_verdict(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="partial")
    RunLog(outcome.paths.events).log("planner", "llm_call", ok=False, error="429 rate limit")
    assert score(outcome, hidden_dir(tmp_path), settings).infra is False


@pytest.mark.parametrize("text, expected", [
    ("Tokens: 10k sent, 1.5k received.", 11500),
    ("Tokens: 2.3k sent, 842 received. Cost: $0.00", 3142),
    ("Tokens: 1,234 sent, 56 received.", 1290),
    ("Tokens: 1k sent, 1k received.\nnoise\nTokens: 2k sent, 3 received.", 4003),
    ("no token line here", 0),
])
def test_parse_aider_tokens(text, expected):
    assert parse_aider_tokens(text) == expected


def test_a_raising_run_is_recorded_as_error_and_the_loop_continues(mini_repo, tmp_path, monkeypatch):
    evals_dir = tmp_path / "evals"
    for stem in ("01-a", "02-b"):
        (evals_dir / "requests").mkdir(parents=True, exist_ok=True)
        (evals_dir / "requests" / f"{stem}.md").write_text("do it", encoding="utf-8")
        d = evals_dir / "hidden_tests" / stem
        d.mkdir(parents=True)
        (d / "test_hidden_mul.py").write_text(HIDDEN_TESTS, encoding="utf-8")
    monkeypatch.setattr(evals, "EVALS_DIR", evals_dir)
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)
    calls = []

    def fake_pipeline(request_path, repo, settings, run_id=None, **kw):
        calls.append(request_path.stem)
        if request_path.stem == "01-a":
            raise RuntimeError("boom | with pipe")
        outcome, _ = finished_run(mini_repo, tmp_path, run_id=run_id)
        return outcome

    monkeypatch.setattr(evals, "run_problem", fake_pipeline)
    rows = run_evals(settings)
    assert calls == ["01-a", "02-b"]
    assert [r.verdict for r in rows] == ["error", "full_green"]
    assert rows[0].hidden_total == 2 and rows[0].hidden_passed == 0 and "boom" in rows[0].notes
    assert (rows[1].hidden_passed, rows[1].hidden_total) == (1, 2)
    [report] = list(settings.runs_root.glob("evals-*.md"))
    text = report.read_text(encoding="utf-8")
    assert "| 01-a | error | 0/0 | 0/2 |" in text and "| 02-b | full_green | 2/2 | 1/2 |" in text
    assert "Totals: 1/4" in text
    assert "| request | verdict | features | hidden passed/total | suite green | loops | tokens | wall s | infra | notes |" in text

    calls.clear()
    assert [r.request for r in run_evals(settings, only=["02-b"])] == ["02-b"]
    assert calls == ["02-b"]
    with pytest.raises(ValueError, match="unknown eval request"):
        run_evals(settings, only=["nope"])


def test_cli_eval_passes_only(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(evals, "run_evals", lambda settings, only=None: seen.setdefault("only", only) and [] or [])
    assert cli.main(["eval", "--only", "01-pluck", "04-read-only"]) == 0
    assert seen["only"] == ["01-pluck", "04-read-only"]


@pytest.mark.parametrize("coder_event, expected", [
    ({"timed_out": True, "log_tail": ""}, True),
    ({"timed_out": False, "log_tail": "litellm.RateLimitError: slow down"}, True),
    ({"timed_out": False, "log_tail": "HTTP/1.1 504 Gateway Timeout"}, True),
    ({"timed_out": False, "log_tail": "Request too large for model x"}, True),
    ({"timed_out": False, "log_tail": "upstream connect error"}, True),
    ({"timed_out": False, "log_tail": "status 429 Too Many Requests"}, True),
    ({"timed_out": False, "log_tail": "Tokens: 14290 sent, 1429 received. line 4290"}, False),
    ({"timed_out": False, "log_tail": "Applied edit to tinydb/table.py"}, False),
])
def test_infra_from_coder_events(mini_repo, tmp_path, coder_event, expected):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="no_progress")
    RunLog(outcome.paths.events).log("coder", "coder", coder="aider", ok=False, **coder_event)
    assert score(outcome, hidden_dir(tmp_path), settings).infra is expected


def test_429_in_an_error_field_must_be_a_standalone_code(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="error")
    RunLog(outcome.paths.events).log("planner", "llm_call", ok=False, error="failed after 14290 ms")
    assert score(outcome, hidden_dir(tmp_path), settings).infra is False


def test_keyboard_interrupt_keeps_the_rows_done_so_far(mini_repo, tmp_path, monkeypatch):
    evals_dir = tmp_path / "evals"
    for stem in ("01-a", "02-b"):
        (evals_dir / "requests").mkdir(parents=True, exist_ok=True)
        (evals_dir / "requests" / f"{stem}.md").write_text("do it", encoding="utf-8")
        d = evals_dir / "hidden_tests" / stem
        d.mkdir(parents=True)
        (d / "test_hidden_mul.py").write_text(HIDDEN_TESTS, encoding="utf-8")
    monkeypatch.setattr(evals, "EVALS_DIR", evals_dir)
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)

    def fake_pipeline(request_path, repo, settings, run_id=None, **kw):
        if request_path.stem == "02-b":
            raise KeyboardInterrupt
        outcome, _ = finished_run(mini_repo, tmp_path, run_id=run_id)
        return outcome

    monkeypatch.setattr(evals, "run_problem", fake_pipeline)
    with pytest.raises(KeyboardInterrupt):
        run_evals(settings)
    [report] = list(settings.runs_root.glob("evals-*.md"))  # one file for the whole session
    text = report.read_text(encoding="utf-8")
    assert "| 01-a | full_green | 2/2 | 1/2 |" in text and "02-b" not in text


def _one_request(tmp_path, monkeypatch, stem="01-a"):
    evals_dir = tmp_path / "evals"
    (evals_dir / "requests").mkdir(parents=True)
    (evals_dir / "requests" / f"{stem}.md").write_text("do it", encoding="utf-8")
    d = evals_dir / "hidden_tests" / stem
    d.mkdir(parents=True)
    (d / "test_hidden_mul.py").write_text(HIDDEN_TESTS, encoding="utf-8")
    monkeypatch.setattr(evals, "EVALS_DIR", evals_dir)


def test_pipeline_raise_with_run_copy_is_still_scored(mini_repo, tmp_path, monkeypatch):
    _one_request(tmp_path, monkeypatch)
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)

    def fake_pipeline(request_path, repo, settings, run_id=None, **kw):
        finished_run(mini_repo, tmp_path, run_id=run_id)  # the run copy with mul implemented survives
        raise RuntimeError("reporter exploded")

    monkeypatch.setattr(evals, "run_problem", fake_pipeline)
    [row] = run_evals(settings)
    assert row.verdict == "error"
    assert (row.hidden_passed, row.hidden_total) == (1, 2)  # real counts, not 0/static
    assert "reporter exploded" in row.notes


def test_scoring_failure_keeps_the_real_verdict(mini_repo, tmp_path, monkeypatch):
    _one_request(tmp_path, monkeypatch)
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)

    def fake_pipeline(request_path, repo, settings, run_id=None, **kw):
        return finished_run(mini_repo, tmp_path, run_id=run_id)[0]

    def bad_score(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(evals, "run_problem", fake_pipeline)
    monkeypatch.setattr(evals, "score_run", bad_score)
    [row] = run_evals(settings)
    assert row.verdict == "full_green"
    assert (row.features_done, row.features_total) == (2, 2)
    assert "scoring failed" in row.notes and "disk full" in row.notes


def test_score_run_uses_test_timeout(mini_repo, tmp_path, monkeypatch):
    seen = []
    real = evals.run_tests
    monkeypatch.setattr(evals, "run_tests", lambda *a: seen.append(a[3]) or real(*a))
    outcome, settings = finished_run(mini_repo, tmp_path)
    settings.test_timeout_s, settings.coder_timeout_s = 321, 5
    score(outcome, hidden_dir(tmp_path), settings)
    assert seen == [321, 321]  # before and after the hidden tests are copied


def test_coder_call_without_token_counts_is_flagged(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    RunLog(outcome.paths.events).log("coder", "coder", coder="openhands", log_tail="done")
    row = score(outcome, hidden_dir(tmp_path), settings)
    assert row.tokens == 0 and "coder tokens unavailable" in row.notes


# ---- stack-aware scoring (Task 15b) ----

NODE_LIKE = StackProfile(
    name="node-like", detect=["package.json"], test_cmd=["fake"], test_globs=["*.test.ts"], test_dirs=["tests"],
    skip_pattern=r"\.skip\(", right_reason=["x"], test_decl=r"(?<![\w.$])(?:it|test)\s*\(", source_exts=[".ts"],
)


def _ts_hidden(tmp_path: Path) -> Path:
    d = tmp_path / "ts hidden"
    d.mkdir()
    (d / "ship.test.ts").write_text(
        "import { ship } from '../../src';\n"
        "it('a', () => {});\nit('b', () => {});\ntest('c', () => {});\n", encoding="utf-8")
    return d


def test_score_by_set_difference_node_like(mini_repo, tmp_path, monkeypatch):
    """Ids are whatever the runner reports: the hidden ones are the ids that appear once the files are copied."""
    outcome, settings = finished_run(mini_repo, tmp_path)
    calls = []
    results = iter([
        TestResult({"old one", "old two"}, set(), False, ""),
        TestResult({"old one", "old two", "ship a", "ship b"}, {"ship c"}, False, ""),
    ])

    def fake_run_tests(repo, profile, junit, timeout):
        calls.append((profile.name, (Path(repo) / "tests" / "hidden" / "ship.test.ts").exists()))
        return next(results)

    monkeypatch.setattr(evals, "run_tests", fake_run_tests)
    row = score_run(outcome, _ts_hidden(tmp_path), settings, NODE_LIKE, "tests/hidden", "11-ts")
    assert calls == [("node-like", False), ("node-like", True)]  # once before the copy, once after
    assert (row.hidden_passed, row.hidden_total) == (2, 3)
    assert row.suite_green is True and row.request == "11-ts"
    assert not (outcome.paths.repo / "tests" / "hidden").exists()


def test_old_failures_are_not_hidden_failures(mini_repo, tmp_path, monkeypatch):
    outcome, settings = finished_run(mini_repo, tmp_path)
    results = iter([TestResult({"old one"}, {"old two"}, False, ""),
                    TestResult({"old one", "ship a"}, {"old two", "ship b", "ship c"}, False, "")])
    monkeypatch.setattr(evals, "run_tests", lambda *a: next(results))
    row = score_run(outcome, _ts_hidden(tmp_path), settings, NODE_LIKE, "tests/hidden")
    assert (row.hidden_passed, row.hidden_total) == (1, 3)
    assert row.suite_green is False  # the old failure is not a hidden one


def test_eval_spec_defaults_and_toml(tmp_path, monkeypatch):
    evals_dir = tmp_path / "evals"
    (evals_dir / "requests").mkdir(parents=True)
    monkeypatch.setattr(evals, "EVALS_DIR", evals_dir)
    assert load_eval_spec("01-a") == EvalSpec(repo=None, ref=None, hidden_dest="tests/hidden")
    (evals_dir / "requests" / "02-b.toml").write_text(
        'repo = "workspace/ts-shop"\nref = "main"\nhidden_dest = "spec/hidden"\n', encoding="utf-8")
    assert load_eval_spec("02-b") == EvalSpec(repo="workspace/ts-shop", ref="main", hidden_dest="spec/hidden")
    (evals_dir / "requests" / "03-c.toml").write_text('repo = "x"\n', encoding="utf-8")
    assert load_eval_spec("03-c").hidden_dest == "tests/hidden"


def test_hidden_crash_counts_statically(mini_repo, tmp_path, monkeypatch):
    outcome, settings = finished_run(mini_repo, tmp_path)
    results = iter([TestResult({"old one"}, set(), False, ""), TestResult(set(), set(), True, "Test suite failed to run")])
    monkeypatch.setattr(evals, "run_tests", lambda *a: next(results))
    row = score_run(outcome, _ts_hidden(tmp_path), settings, NODE_LIKE, "tests/hidden")
    assert (row.hidden_passed, row.hidden_total) == (0, 3)  # 3 it(/test( declarations
    assert "crashed" in row.notes
    assert row.suite_green is False


def test_a_python_crash_counts_python_declarations(mini_repo, tmp_path, monkeypatch):
    outcome, settings = finished_run(mini_repo, tmp_path)
    results = iter([TestResult({"old one"}, set(), False, ""), TestResult(set(), set(), True, "collection error")])
    monkeypatch.setattr(evals, "run_tests", lambda *a: next(results))
    row = score_run(outcome, hidden_dir(tmp_path), settings, PROFILE, "tests/hidden")
    assert (row.hidden_passed, row.hidden_total) == (0, 2)


def test_a_suite_that_fails_to_compile_still_counts_every_hidden_test(mini_repo, tmp_path, monkeypatch):
    """ts-jest reports an uncompilable file as one suite-level failure: the total comes from the declarations."""
    outcome, settings = finished_run(mini_repo, tmp_path)
    results = iter([TestResult({"old one"}, set(), False, ""),
                    TestResult({"old one"}, {"tests/hidden/ship.test.ts"}, False, "")])
    monkeypatch.setattr(evals, "run_tests", lambda *a: next(results))
    row = score_run(outcome, _ts_hidden(tmp_path), settings, NODE_LIKE, "tests/hidden")
    assert (row.hidden_passed, row.hidden_total) == (0, 3)


def test_scoring_restores_a_hidden_dest_file_that_existed(mini_repo, tmp_path, monkeypatch):
    outcome, settings = finished_run(mini_repo, tmp_path)
    existing = outcome.paths.repo / "tests" / "hidden" / "ship.test.ts"
    existing.parent.mkdir(parents=True)
    existing.write_text("original", encoding="utf-8")
    monkeypatch.setattr(evals, "run_tests", lambda *a: TestResult(set(), set(), False, "", empty=True))
    score_run(outcome, _ts_hidden(tmp_path), settings, NODE_LIKE, "tests/hidden")
    assert existing.read_text(encoding="utf-8") == "original"


def test_eval_rows_have_features(mini_repo, tmp_path, monkeypatch):
    _one_request(tmp_path, monkeypatch)
    (tmp_path / "evals" / "requests" / "01-a.toml").write_text('ref = "v1"\n', encoding="utf-8")
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo, ask_questions=True)
    seen = {}

    def fake_run_problem(problem, repo, settings, ref=None, run_id=None, overrides=None, **kw):
        seen.update(problem=problem.name, repo=repo, ref=ref, run_id=run_id, ask=settings.ask_questions,
                    overrides=overrides)
        return finished_run(mini_repo, tmp_path, run_id=run_id, verdict="partial", features=("done", "partial", "failed"))[0]

    monkeypatch.setattr(evals, "run_problem", fake_run_problem)
    [row] = run_evals(settings)
    assert (row.features_done, row.features_total) == (1, 3)
    assert seen["problem"] == "01-a.md" and seen["repo"] == str(mini_repo) and seen["ref"] == "v1"
    assert seen["ask"] is False and seen["overrides"] == {"ask_questions": False}
    assert seen["run_id"].startswith("eval-") and seen["run_id"].endswith("-01-a")
    assert settings.ask_questions is True  # the caller's settings are not changed
    [report] = list(settings.runs_root.glob("evals-*.md"))
    assert "| 01-a | partial | 1/3 | 1/2 |" in report.read_text(encoding="utf-8")


def test_a_spec_repo_is_resolved_against_the_project_root(mini_repo, tmp_path, monkeypatch):
    _one_request(tmp_path, monkeypatch)
    (tmp_path / "evals" / "requests" / "01-a.toml").write_text('repo = "workspace/ts-shop"\n', encoding="utf-8")
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo, workspace_root=tmp_path / "workspace")
    seen = []
    monkeypatch.setattr(evals, "run_problem", lambda problem, repo, settings, **kw: (
        seen.append(repo), finished_run(mini_repo, tmp_path, run_id=kw["run_id"])[0])[1])
    run_evals(settings)
    assert Path(seen[0]) == tmp_path / "workspace" / "ts-shop"


def test_a_workspace_spec_repo_resolves_against_workspace_root(tmp_path):
    settings = Settings(workspace_root=tmp_path / "custom ws")
    spec = EvalSpec(repo="workspace/ts-shop")
    assert Path(evals._repo_source(spec, settings)) == tmp_path / "custom ws" / "ts-shop"


def test_loops_sum_across_attempts_of_a_feature():
    events = [
        {"kind": "loop_start", "feature": "f1"}, {"kind": "coder", "feature": "f1", "loop": 1},
        {"kind": "coder", "feature": "f1", "loop": 2},
        {"kind": "loop_start", "feature": "f1"}, {"kind": "coder", "feature": "f1", "loop": 1},
        {"kind": "coder", "feature": "f2", "loop": 1},
    ]
    assert evals._loops(events) == 4
