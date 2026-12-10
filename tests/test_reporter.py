import json
from datetime import datetime, timezone
from pathlib import Path

from factory.orchestrator import RunOutcome
from factory.reporter import build_status, write_report, write_status
from factory.workspace import RunPaths

T0 = 1_000_000.0
NOW = datetime.fromtimestamp(T0 + 100, tz=timezone.utc)


def ev(kind, agent="orchestrator", dt=0.0, **fields):
    return {"ts": T0 + dt, "agent": agent, "kind": kind, **fields}


def llm(total, dt=1.0, **fields):
    return ev("llm_call", "planner", dt, prompt_tokens=total - 5, completion_tokens=5, ok=True, **fields)


def test_build_status_sums_tokens():
    events = [ev("run_start", run_id="r1"), llm(10), llm(20), llm(30)]
    status = build_status(events, NOW)
    assert status["tokens"] == 60
    assert status["llm_calls"] == 3
    assert status["run_id"] == "r1"
    assert status["stage"] == "planner"
    assert status["elapsed_s"] == 100
    assert status["verdict"] is None


def test_build_status_counts_rate_limits():
    events = [llm(10), ev("llm_call", "planner", 2, ok=False, error="429 Too Many Requests")]
    status = build_status(events, NOW)
    assert status["rate_limited"] == 1
    assert status["llm_calls"] == 2
    assert status["tokens"] == 10  # failed calls carry no usage


def test_build_status_verdict_from_run_end():
    events = [ev("run_start", run_id="r1"), ev("verify", loop=2), ev("run_end", dt=50, verdict="partial")]
    status = build_status(events, NOW)
    assert status["verdict"] == "partial"
    assert status["loop"] == 2
    assert status["elapsed_s"] == 50  # frozen at run_end, not at `now`
    assert status["last_event"]["kind"] == "run_end"


def test_build_status_empty():
    assert build_status([], NOW)["stage"] is None


def make_paths(tmp_path: Path) -> RunPaths:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return RunPaths(run_dir, run_dir / "repo", run_dir / "events.jsonl", run_dir / "status.json",
                    run_dir / "report.md", run_dir / "plan.json", run_dir / "CONTEXT.md")


def make_outcome(paths, **kw) -> RunOutcome:
    base = dict(run_id="r1", verdict="full_green", final_sha="abc", loops=2, new_tests_passed=3,
                new_tests_total=3, reviewer_approved=True, paths=paths)
    base.update(kw)
    return RunOutcome(**base)


def test_write_report_contains_verdict(tmp_path):
    paths = make_paths(tmp_path)
    paths.plan.write_text(json.dumps({"summary": "Add pluck", "assumptions": ["ids are ints"]}), encoding="utf-8")
    events = [
        ev("run_start", run_id="r1"),
        llm(100, 1),
        ev("llm_call", "planner", 2, ok=False, error="429 Too Many Requests"),
        ev("run_end", dt=65, verdict="full_green"),
    ]
    write_report(paths, make_outcome(paths), events)
    text = paths.report.read_text(encoding="utf-8")
    assert "full_green" in text
    assert "3/3" in text
    assert "Add pluck" in text and "ids are ints" in text
    assert "Total tokens: 100" in text
    assert "LLM calls: 2" in text
    assert "Rate limited (429): 1" in text
    assert "Wall time: 1m 5s" in text
    assert "Reviewer approved: yes" in text
    assert "WARNING" not in text


def test_write_report_warns_when_no_new_tests(tmp_path):
    paths = make_paths(tmp_path)
    outcome = make_outcome(paths, verdict="no_progress", new_tests_passed=0, new_tests_total=0,
                           reviewer_approved=None)
    write_report(paths, outcome, [ev("run_start", run_id="r1")])
    assert "WARNING: no valid new tests" in paths.report.read_text(encoding="utf-8")


def test_write_report_warns_green_but_not_approved(tmp_path):
    paths = make_paths(tmp_path)
    events = [ev("verify", loop=1, passed=10, failed=0, crashed=False)]
    outcome = make_outcome(paths, verdict="partial", reviewer_approved=False)
    write_report(paths, outcome, events)
    assert "WARNING: tests were green but the reviewer never approved" in paths.report.read_text(encoding="utf-8")


def test_write_report_lists_failing_tests_from_last_verify(tmp_path):
    paths = make_paths(tmp_path)
    events = [
        ev("verify", loop=1, failed=2, failed_ids=["a::old"]),
        ev("verify", loop=2, failed=1, failed_ids=["tests.test_x::test_pluck"]),
    ]
    outcome = make_outcome(paths, verdict="partial", new_tests_passed=2, reviewer_approved=None)
    write_report(paths, outcome, events)
    text = paths.report.read_text(encoding="utf-8")
    assert "tests.test_x::test_pluck" in text
    assert "a::old" not in text


def test_write_report_lists_wrong_reason_attempts_and_revision(tmp_path):
    paths = make_paths(tmp_path)
    events = [
        ev("tests_wrong_reason", attempt=1, tests={"tests.test_factory_x::test_a": "TypeError: 'X' object is not callable"}),
        ev("tests_revised", loop=2, tests=["tests.test_factory_x::test_a"], new_passed=1),
    ]
    write_report(paths, make_outcome(paths), events)
    text = paths.report.read_text(encoding="utf-8")
    assert "## Test quality" in text
    assert "Test Writer attempt 1: tests.test_factory_x::test_a: TypeError: 'X' object is not callable" in text
    assert "Mid-run test revision: yes (after loop 2; 1 new test(s) passing)" in text


def test_write_report_revision_rejected_and_none(tmp_path):
    paths = make_paths(tmp_path)
    write_report(paths, make_outcome(paths), [ev("tests_revision_rejected", loop=2, reason="bad json")])
    text = paths.report.read_text(encoding="utf-8")
    assert "Mid-run test revision: rejected after loop 2 (bad json)" in text
    assert "wrong reason" not in text.lower()
    write_report(paths, make_outcome(paths), [])
    text = paths.report.read_text(encoding="utf-8")
    assert "Mid-run test revision: no" in text
    assert "Test Writer attempt" not in text


def test_write_status_writes_run_and_latest_files(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(json.dumps(ev("run_start", run_id="r1")) + "\n", encoding="utf-8")
    status = write_status(run_dir, tmp_path / "runs")
    assert status["run_id"] == "r1"
    assert json.loads((run_dir / "status.json").read_text(encoding="utf-8"))["run_id"] == "r1"
    assert json.loads((tmp_path / "runs" / "latest-status.json").read_text(encoding="utf-8"))["run_id"] == "r1"


def test_reporter_main_exits_when_run_ended(tmp_path):
    from factory.reporter import main

    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(
        json.dumps(ev("run_start", run_id="r1")) + "\n" + json.dumps(ev("run_end", dt=5, verdict="full_green")) + "\n",
        encoding="utf-8",
    )
    assert main([str(run_dir), "--interval", "60", "--runs-root", str(tmp_path / "runs")]) == 0
    assert json.loads((tmp_path / "runs" / "latest-status.json").read_text(encoding="utf-8"))["verdict"] == "full_green"


def test_build_status_rate_limit_is_a_standalone_429_or_rate_limit_text():
    events = [
        llm(10),
        ev("llm_call", "planner", 2, ok=False, error="failed after 14290 ms"),
        ev("llm_call", "planner", 3, ok=False, error="litellm.RateLimitError: slow down"),
        ev("llm_call", "planner", 4, ok=False, error="Error code: 429"),
    ]
    assert build_status(events, NOW)["rate_limited"] == 2
