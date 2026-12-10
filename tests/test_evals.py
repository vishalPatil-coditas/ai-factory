import json
from pathlib import Path

import pytest

from factory import cli, evals
from factory.config import Settings
from factory.events import RunLog
from factory.evals import EvalRow, parse_aider_tokens, run_evals, score_run
from factory.orchestrator import RunOutcome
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


def finished_run(mini_repo: Path, tmp_path: Path, run_id: str = "r1", verdict: str = "full_green") -> tuple[RunOutcome, Settings]:
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)
    paths = create_run(mini_repo, settings.runs_root, run_id)
    (paths.repo / "calc.py").write_text(
        "def add(a, b): return a + b\ndef mul(a, b): return a * b\n", encoding="utf-8", newline="\n"
    )
    return RunOutcome(run_id, verdict, "abc", 2, 0, 0, True, paths), settings


def test_score_run_counts_hidden(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    row = score_run(outcome, hidden_dir(tmp_path), settings)
    assert (row.hidden_passed, row.hidden_total) == (1, 2)
    assert row.suite_green is True  # the 2 original tests still pass; only hidden tests fail
    assert row.verdict == "full_green" and row.loops == 2
    assert (outcome.paths.repo / "tests" / "hidden" / "test_hidden_mul.py").exists()


def test_score_run_suite_not_green_when_old_test_fails(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    (outcome.paths.repo / "calc.py").write_text("def add(a, b): return 0\ndef mul(a, b): return a * b\n", encoding="utf-8")  # add regressed
    row = score_run(outcome, hidden_dir(tmp_path), settings)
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
    row = score_run(outcome, hidden_dir(tmp_path), settings)
    assert row.tokens == 120 + 2300 + 500  # the coder's tokens are counted once, not again from its log tail
    assert "coder tokens unavailable" not in row.notes
    assert row.infra is True
    assert row.wall_s >= 0


def test_infra_needs_an_errored_verdict(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="partial")
    RunLog(outcome.paths.events).log("planner", "llm_call", ok=False, error="429 rate limit")
    assert score_run(outcome, hidden_dir(tmp_path), settings).infra is False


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

    def fake_pipeline(request_path, settings, run_id=None, **kw):
        calls.append(request_path.stem)
        if request_path.stem == "01-a":
            raise RuntimeError("boom | with pipe")
        outcome, _ = finished_run(mini_repo, tmp_path, run_id=run_id)
        return outcome

    monkeypatch.setattr(evals, "run_pipeline", fake_pipeline)
    rows = run_evals(settings)
    assert calls == ["01-a", "02-b"]
    assert [r.verdict for r in rows] == ["error", "full_green"]
    assert rows[0].hidden_total == 2 and rows[0].hidden_passed == 0 and "boom" in rows[0].notes
    assert (rows[1].hidden_passed, rows[1].hidden_total) == (1, 2)
    [report] = list(settings.runs_root.glob("evals-*.md"))
    text = report.read_text(encoding="utf-8")
    assert "| 01-a | error | 0/2 |" in text and "| 02-b | full_green | 1/2 |" in text
    assert "Totals: 1/4" in text
    assert "| request | verdict | hidden passed/total | suite green | loops | tokens | wall s | infra | notes |" in text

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
    assert score_run(outcome, hidden_dir(tmp_path), settings).infra is expected


def test_429_in_an_error_field_must_be_a_standalone_code(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path, verdict="error")
    RunLog(outcome.paths.events).log("planner", "llm_call", ok=False, error="failed after 14290 ms")
    assert score_run(outcome, hidden_dir(tmp_path), settings).infra is False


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

    def fake_pipeline(request_path, settings, run_id=None, **kw):
        if request_path.stem == "02-b":
            raise KeyboardInterrupt
        outcome, _ = finished_run(mini_repo, tmp_path, run_id=run_id)
        return outcome

    monkeypatch.setattr(evals, "run_pipeline", fake_pipeline)
    with pytest.raises(KeyboardInterrupt):
        run_evals(settings)
    [report] = list(settings.runs_root.glob("evals-*.md"))  # one file for the whole session
    text = report.read_text(encoding="utf-8")
    assert "| 01-a | full_green | 1/2 |" in text and "02-b" not in text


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

    def fake_pipeline(request_path, settings, run_id=None, **kw):
        finished_run(mini_repo, tmp_path, run_id=run_id)  # the run copy with mul implemented survives
        raise RuntimeError("reporter exploded")

    monkeypatch.setattr(evals, "run_pipeline", fake_pipeline)
    [row] = run_evals(settings)
    assert row.verdict == "error"
    assert (row.hidden_passed, row.hidden_total) == (1, 2)  # real counts, not 0/static
    assert "reporter exploded" in row.notes


def test_scoring_failure_keeps_the_real_verdict(mini_repo, tmp_path, monkeypatch):
    _one_request(tmp_path, monkeypatch)
    settings = Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo)

    def fake_pipeline(request_path, settings, run_id=None, **kw):
        return finished_run(mini_repo, tmp_path, run_id=run_id)[0]

    def bad_score(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(evals, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(evals, "score_run", bad_score)
    [row] = run_evals(settings)
    assert row.verdict == "full_green"
    assert row.loops == 2
    assert "scoring failed" in row.notes and "disk full" in row.notes


def test_score_run_uses_test_timeout(mini_repo, tmp_path, monkeypatch):
    seen = []
    real = evals.run_tests
    monkeypatch.setattr(evals, "run_tests", lambda *a: seen.append(a[3]) or real(*a))
    outcome, settings = finished_run(mini_repo, tmp_path)
    settings.test_timeout_s, settings.coder_timeout_s = 321, 5
    score_run(outcome, hidden_dir(tmp_path), settings)
    assert seen == [321]


def test_coder_call_without_token_counts_is_flagged(mini_repo, tmp_path):
    outcome, settings = finished_run(mini_repo, tmp_path)
    RunLog(outcome.paths.events).log("coder", "coder", coder="openhands", log_tail="done")
    row = score_run(outcome, hidden_dir(tmp_path), settings)
    assert row.tokens == 0 and "coder tokens unavailable" in row.notes
