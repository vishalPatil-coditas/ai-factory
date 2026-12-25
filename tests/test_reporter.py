import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from factory.orchestrator import RunOutcome
from factory.reporter import (
    build_status,
    guardrails,
    usage_by_agent,
    write_report,
    write_status,
)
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


def test_write_status_logs_each_write_as_trail_activity(tmp_path):
    from factory.events import RunLog

    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text(json.dumps(ev("run_start", run_id="r1")) + "\n", encoding="utf-8")
    log = RunLog(run_dir / "events.jsonl")
    write_status(run_dir, tmp_path / "runs", log=log)
    writes = [e for e in log.read() if e["kind"] == "status_write"]
    assert len(writes) == 1 and writes[0]["agent"] == "reporter"
    assert writes[0]["files"] == ["status.json", "status.md"]
    # the trail's own line is not progress: the next status still reports the run's last real event
    assert write_status(run_dir, tmp_path / "runs")["last_event"]["kind"] == "run_start"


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


# ---- slide-20 status report (Task 12) ----

import subprocess  # noqa: E402

from factory.reporter import count_commits, render_status_md  # noqa: E402

TEMPLATE = (Path(__file__).resolve().parent.parent / "templates" / "status.md").read_text(encoding="utf-8")


def manager(features=(("f1", "one"), ("f2", "two"), ("f3", "three")), dt=2.0, questions=0):
    return ev("manager", "manager", dt, features=[{"id": i, "title": t} for i, t in features], questions=questions)


def test_template_is_the_slide_20_block():
    assert TEMPLATE == (
        "# status · team {team} · {time}\n"
        "task:      {task}\n"
        "station:   {station}\n"
        "tests:     {tests}\n"
        "commits:   {commits}\n"
        "cost:      {cost}\n"
        "stuck on:  {stuck}\n"
    )


def test_render_matches_slide_shape():
    events = [
        ev("run_start", run_id="r1"),
        manager(),
        ev("feature_start", "orchestrator", 3, index=2, total=3, id="f2", title="cleaning costs"),
        llm(1000, 4, alias="coder"),
        llm(500, 5, alias="coder"),
        ev("verify", dt=6, passed=14, failed=2),
    ]
    status = build_status(events, NOW, commits=23, prices_per_mtok={"coder": 560.0})
    assert render_status_md(status, TEMPLATE, "agent-grid", "14:45") == (
        "# status · team agent-grid · 14:45\n"
        "task:      2 of 3 · cleaning costs\n"
        "station:   verify\n"
        "tests:     14 of 16 passing\n"
        "commits:   23 so far\n"
        "cost:      $0.84 so far · 1500 tokens\n"
        "stuck on:  nothing\n"
    )


def test_task_line_before_manager():
    status = build_status([ev("run_start", run_id="r1"), ev("stack", "stack", 1)], NOW)
    assert status["task_index"] == 0 and status["task_total"] is None
    text = render_status_md(status, TEMPLATE, "t", "10:00")
    assert "task:      0 of ? · understanding the problem\n" in text
    assert "station:   understand\n" in text
    assert "tests:     not run yet\n" in text


def test_task_line_during_feature():
    events = [ev("run_start", run_id="r1"), manager(),
              ev("feature_start", dt=3, index=1, total=3, id="f1", title="one"),
              ev("feature_end", dt=4, id="f1", status="done", new_passed=2, new_total=2,
                 holdout_passed=0, holdout_total=0),
              ev("feature_start", dt=5, index=2, total=3, id="f2", title="two")]
    status = build_status(events, NOW)
    assert (status["task_index"], status["task_total"], status["task_title"]) == (2, 3, "two")
    assert status["features"] == [
        {"id": "f1", "title": "one", "status": "done"},
        {"id": "f2", "title": "two", "status": "running"},
        {"id": "f3", "title": "three", "status": "pending"},
    ]
    assert "task:      2 of 3 · two\n" in render_status_md(status, TEMPLATE, "t", "10:00")


def test_a_skipped_feature_shows_its_reason_until_it_is_built():
    plan = ev("manager", "manager", 1, features=[{"id": "f1", "title": "one"},
                                                 {"id": "f2", "title": "two", "needs": ["f1"]}], questions=0)
    events = [ev("run_start", run_id="r1"), plan,
              ev("feature_start", dt=3, index=1, total=2, id="f1", title="one"),
              ev("feature_end", dt=4, id="f1", status="failed", summary="tests still failing"),
              ev("feature_skipped", dt=5, id="f2", title="two", needs=["f1"], summary="needs f1, which failed")]
    status = build_status(events, NOW)
    assert status["features"][1] == {"id": "f2", "title": "two", "status": "skipped", "needs": ["f1"],
                                     "reason": "needs f1, which failed"}
    assert status["stuck_on"] == "feature f1 failed: tests still failing; f2 skipped"
    assert status["station"] != "done" and status["features_done"] == 0

    unblocked = [*events, ev("feature_end", dt=6, id="f1", status="done"), ev("feature_unblocked", dt=7, id="f2")]
    assert build_status(unblocked, NOW)["features"][1] == {"id": "f2", "title": "two", "status": "pending",
                                                           "needs": ["f1"]}
    built = [*unblocked, ev("feature_start", dt=8, index=2, total=2, id="f2", title="two")]
    assert build_status(built, NOW)["features"][1]["status"] == "running"


def test_task_line_and_station_after_run_end():
    events = [ev("run_start", run_id="r1"), manager(),
              ev("feature_end", dt=4, id="f1", status="done", new_passed=1, new_total=1,
                 holdout_passed=0, holdout_total=0),
              ev("run_end", dt=9, verdict="partial", features_done=2, features_total=3,
                 delivery_branch="factory/r1", final_sha="abc")]
    status = build_status(events, NOW)
    assert status["station"] == "done"
    assert status["delivery_branch"] == "factory/r1"
    text = render_status_md(status, TEMPLATE, "t", "10:00")
    assert "task:      2 of 3 done\n" in text
    assert "station:   done\n" in text


def test_station_mapping():
    def station(*events):
        return build_status([ev("run_start", run_id="r1"), *events], NOW)["station"]

    # agent map when the kind says nothing
    assert station(ev("x", "analyst", 1)) == "understand"
    assert station(ev("x", "manager", 1)) == "understand"
    assert station(ev("x", "stack", 1)) == "understand"
    assert station(ev("x", "planner", 1)) == "plan"
    assert station(ev("x", "test_writer", 1)) == "test"
    assert station(ev("x", "coder", 1)) == "build"
    assert station(ev("x", "orchestrator", 1)) == "build"
    assert station(ev("x", "verifier", 1)) == "verify"
    assert station(ev("x", "reviewer", 1)) == "review"
    # the last event's kind wins over the agent (the orchestrator logs these)
    for kind in ("baseline", "verify", "holdout_check", "checkpoint", "revert"):
        assert station(ev(kind, "orchestrator", 1)) == "verify", kind
    for kind in ("review", "review_capped"):
        assert station(ev(kind, "orchestrator", 1)) == "review", kind
    for kind in ("tests_written", "tests_wrong_reason", "tests_revised"):
        assert station(ev(kind, "orchestrator", 1)) == "test", kind
    assert station(ev("run_end", "orchestrator", 1, verdict="full_green")) == "done"


def test_tests_line_from_last_verify():
    events = [ev("baseline", passed=10, failed=1), ev("verify", dt=1, passed=12, failed=2, loop=1),
              ev("holdout_check", dt=2, passed=3, failed=1, loop=1), llm(5, 3)]
    status = build_status(events, NOW)
    assert (status["tests_passed"], status["tests_total"]) == (3, 4)
    assert "tests:     3 of 4 passing\n" in render_status_md(status, TEMPLATE, "t", "10:00")
    status = build_status(events[:2], NOW)
    assert (status["tests_passed"], status["tests_total"]) == (12, 14)
    assert build_status([ev("baseline", passed=4, failed=0)], NOW)["tests_total"] == 4
    assert build_status([llm(5)], NOW)["tests_passed"] is None


def test_cost_line_with_prices():
    events = [llm(1_000_000, 1, alias="coder"), llm(500_000, 2, alias="planner"), llm(1_000_000, 3, alias="mystery"),
              llm(100, 4)]
    status = build_status(events, NOW, prices_per_mtok={"coder": 0.5, "planner": 2.0})
    assert status["cost_usd"] == 1.5
    assert status["tokens"] == 2_500_100
    assert "cost:      $1.50 so far · 2500100 tokens\n" in render_status_md(status, TEMPLATE, "t", "10:00")
    free = build_status(events, NOW)
    assert free["cost_usd"] == 0
    assert "cost:      $0.00 so far" in render_status_md(free, TEMPLATE, "t", "10:00")


def test_stuck_waiting_for_answers():
    events = [ev("run_start", run_id="r1"),
              ev("questions_wait", "manager", 90, ids=["q1", "q2"], timeout_s=300, deadline_ts=T0 + 100 + 150)]
    status = build_status(events, NOW)
    assert status["stuck_on"] == "waiting for answers (q1, q2), 3m left"  # 150 s rounds up
    assert status["questions"] == [{"id": "q1", "deadline_ts": T0 + 250}, {"id": "q2", "deadline_ts": T0 + 250}]
    done = build_status([*events, ev("questions_done", "manager", 95, answered=["q1"], defaulted=["q2"])], NOW)
    assert done["stuck_on"] == "nothing" and done["questions"] == []
    # waiting outranks a recent rate limit
    both = build_status([*events, ev("llm_call", "planner", 95, ok=False, error="429")], NOW)
    assert both["stuck_on"].startswith("waiting for answers")


def test_stuck_rate_limited_recent_only():
    old = ev("llm_call", "planner", -300, ok=False, error="429 Too Many Requests")  # 400 s before NOW
    recent = ev("llm_call", "planner", 50, ok=False, error="429 Too Many Requests")
    assert build_status([ev("run_start", run_id="r1"), old], NOW)["stuck_on"] == "nothing"
    assert build_status([old, recent], NOW)["stuck_on"] == "rate limited by the model provider"
    assert build_status([old, recent], NOW)["rate_limited"] == 2  # the run total is unchanged


def test_stuck_failed_feature_recent_only_and_error():
    failed = ev("feature_end", dt=50, id="f2", status="failed", new_passed=0, new_total=2,
                holdout_passed=0, holdout_total=0, summary="tests never went green")
    assert build_status([failed], NOW)["stuck_on"] == "feature f2 failed: tests never went green"
    late = datetime.fromtimestamp(T0 + 50 + 601, tz=timezone.utc)
    assert build_status([failed], late)["stuck_on"] == "nothing"
    ok = ev("feature_end", dt=60, id="f3", status="done", new_passed=1, new_total=1, holdout_passed=0, holdout_total=0)
    assert build_status([failed, ok], NOW)["stuck_on"] == "feature f2 failed: tests never went green"
    errored = ev("run_end", dt=70, verdict="error", error="RuntimeError: boom")
    assert build_status([errored], NOW)["stuck_on"] == "error: RuntimeError: boom"
    assert build_status([ev("run_end", dt=70, verdict="full_green")], NOW)["stuck_on"] == "nothing"


def test_stuck_nothing():
    status = build_status([ev("run_start", run_id="r1", team="x"), llm(5, 1)], NOW)
    assert status["stuck_on"] == "nothing"
    assert render_status_md(status, TEMPLATE, "t", "10:00").endswith("stuck on:  nothing\n")


def test_resume_reopens_a_finished_run():
    events = [ev("run_start", run_id="r1"), ev("run_end", dt=5, verdict="stopped"),
              ev("run_resume", dt=10, run_id="r1")]
    status = build_status(events, NOW)
    assert status["verdict"] is None and status["station"] != "done"


def _status_dir(tmp_path):
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    events = [ev("run_start", run_id="r1"), manager(), ev("feature_start", dt=3, index=1, total=3, id="f1", title="one")]
    (run_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return run_dir


def test_write_status_writes_md_and_export(tmp_path):
    run_dir = _status_dir(tmp_path)
    export = tmp_path / "out" / "deep" / "status.md"
    status = write_status(run_dir, tmp_path / "runs", team="agent-grid", export_path=export)
    assert status["team"] == "agent-grid"
    md = (run_dir / "status.md").read_text(encoding="utf-8")
    assert md.startswith("# status · team agent-grid · ")
    assert "task:      1 of 3 · one\n" in md
    assert (tmp_path / "runs" / "latest-status.md").read_text(encoding="utf-8") == md
    assert export.read_text(encoding="utf-8") == md
    data = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    assert data["team"] == "agent-grid" and data["station"] == "build"
    for key in ("task_index", "task_total", "task_title", "tests_passed", "tests_total", "commits", "cost_usd",
                "stuck_on", "features", "questions", "delivery_branch", "run_id", "stage", "tokens", "verdict"):
        assert key in data, key
    assert json.loads((tmp_path / "runs" / "latest-status.json").read_text(encoding="utf-8")) == data


def test_export_failure_is_ignored(tmp_path):
    run_dir = _status_dir(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so it cannot be a parent directory", encoding="utf-8")
    status = write_status(run_dir, tmp_path / "runs", export_path=blocker / "status.md")
    assert status["run_id"] == "r1"
    assert (run_dir / "status.md").exists() and (tmp_path / "runs" / "latest-status.md").exists()


def test_count_commits(mini_repo):
    start = subprocess.run(["git", "rev-parse", "HEAD"], cwd=mini_repo, capture_output=True, text=True,
                           check=True).stdout.strip()
    assert count_commits(mini_repo, start) == 0
    for n in (1, 2):
        (mini_repo / f"f{n}.txt").write_text("x", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=mini_repo, check=True)
        subprocess.run(["git", "commit", "--no-verify", "-m", f"c{n}"], cwd=mini_repo, check=True, capture_output=True)
    assert count_commits(mini_repo, start) == 2
    assert count_commits(mini_repo, "0" * 40) is None
    assert count_commits(mini_repo / "missing", start) is None
    assert count_commits(mini_repo, "") is None


def test_write_status_counts_commits_from_run_repo(tmp_path, mini_repo):
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    repo = run_dir / "repo"
    subprocess.run(["git", "clone", "-q", str(mini_repo), str(repo)], check=True, capture_output=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    (repo / "n.txt").write_text("x", encoding="utf-8")
    for args in (["add", "-A"], ["-c", "user.name=f", "-c", "user.email=f@x", "commit", "--no-verify", "-m", "m"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (run_dir / "events.jsonl").write_text(json.dumps(ev("run_start", run_id="r1", pristine_sha=sha)) + "\n",
                                          encoding="utf-8")
    assert write_status(run_dir, tmp_path / "runs")["commits"] == 1
    assert "commits:   1 so far\n" in (run_dir / "status.md").read_text(encoding="utf-8")


def test_reporter_main_passes_team_and_export(tmp_path):
    from factory.reporter import main

    run_dir = _status_dir(tmp_path)
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev("run_end", dt=9, verdict="partial", features_done=0, features_total=3)) + "\n")
    export = tmp_path / "exp.md"
    assert main([str(run_dir), "--interval", "5", "--runs-root", str(tmp_path / "runs"),
                 "--team", "tt", "--export", str(export)]) == 0
    assert export.read_text(encoding="utf-8").startswith("# status · team tt · ")


def test_build_status_counts_human_input():
    from factory.reporter import human_input_line
    events = [
        ev("run_start", "orchestrator", 0.0, run_id="r"),
        ev("questions_done", "manager", 1.0, answered=["q1"], defaulted=["q2", "q3"]),
        ev("run_end", "orchestrator", 2.0, verdict="stopped"),
        ev("run_resume", "orchestrator", 3.0),
        ev("questions_skipped", "manager", 4.0, ids=["q4"]),
    ]
    status = build_status(events, NOW)
    assert status["human_input"] == {"answered": ["q1"], "defaulted": 3, "resumes": 1}
    assert human_input_line(status["human_input"]) == \
        "Human input: 1 question answered (q1), 1 resume; 3 questions used their default assumption"
    assert human_input_line({"answered": [], "defaulted": 0, "resumes": 0}) == "Human input: none"


# ---- delivery (build check, PR, review comment, checks, merge, deploy) ----

from factory.reporter import delivery_info, delivery_lines  # noqa: E402

PR_URL = "https://github.com/acme/shop/pull/12"


def test_delivery_info_takes_the_last_event_of_each_step_without_bookkeeping_fields():
    events = [
        ev("build_check", dt=1, status="failed", cmd=["npm", "run", "build"], tail="boom"),
        ev("build_check", dt=2, status="passed", cmd=["npm", "run", "build"], tail="", feature="f1"),
        ev("pr", dt=3, ok=True, action="created", number=12, url=PR_URL, draft=True, base="main"),
        ev("pr_review", dt=4, ok=True),
        ev("pr_checks", dt=5, result="failed", failed=["ci"], counts={"fail": 1}),
        ev("merge", dt=6, ok=False, blocked=["the build check failed"]),
        ev("deploy", dt=7, ok=False, reason="no deploy workflow found"),
        ev("push", dt=8, ok=True),
    ]
    info = delivery_info(events)
    assert set(info) == {"build", "pr", "pr_review", "checks", "merge", "deploy", "push_main"}
    assert info["build"] == {"status": "passed", "cmd": ["npm", "run", "build"], "tail": ""}
    assert info["pr"]["number"] == 12 and "ts" not in info["pr"] and "kind" not in info["pr"]
    assert info["checks"]["failed"] == ["ci"] and info["merge"]["blocked"] == ["the build check failed"]


def test_delivery_info_is_empty_for_a_run_that_delivered_nothing():
    info = delivery_info([ev("run_start", run_id="r1")])
    assert all(v is None for v in info.values()) and len(info) == 7
    assert delivery_lines(info) == [
        "Build: not run", "PR: none", "Review comment: not posted", "Checks: not checked", "Merge: off", "Deploy: off"]


def test_delivery_lines_for_a_full_green_delivery():
    events = [
        ev("build_check", status="passed", cmd=["npm", "run", "build"], tail=""),
        ev("pr", ok=True, action="created", number=12, url=PR_URL, draft=False, base="main"),
        ev("pr_review", ok=True), ev("pr_checks", result="passed", failed=[], counts={"pass": 2}),
        ev("merge", ok=True, sha="abcdef1234567890"),
        ev("deploy", ok=True, workflow="deploy.yml", triggered=False, conclusion="success", url="https://x/run/1"),
    ]
    assert delivery_lines(delivery_info(events)) == [
        "Build: passed (npm run build)", f"PR: {PR_URL}", "Review comment: posted", "Checks: passed",
        "Merge: merged abcdef1", "Deploy: success https://x/run/1"]


def test_delivery_lines_for_a_troubled_delivery():
    events = [
        ev("build_check", status="failed", cmd=["mvn", "-q", "package"], tail="x"),
        ev("pr", ok=True, number=3, url=PR_URL, draft=True),
        ev("pr_review", ok=False, error="HTTP 422"),
        ev("pr_checks", result="failed", failed=["ci", "lint"], counts={}),
        ev("merge", ok=False, blocked=["the verdict is partial, not full_green", "the build check failed"]),
        ev("deploy", ok=False, reason="the pull request was not merged"),
    ]
    assert delivery_lines(delivery_info(events)) == [
        "Build: failed (mvn -q package)", f"PR: {PR_URL} (draft)", "Review comment: failed (HTTP 422)",
        "Checks: failed (ci, lint)",
        "Merge: not merged: the verdict is partial, not full_green; the build check failed",
        "Deploy: failed: the pull request was not merged"]


@pytest.mark.parametrize("events, line", [
    ([ev("build_check", status="not_checked", cmd=[], tail="")], "Build: not checked"),
    ([ev("pr", ok=False, skipped=True, reason="push failed")], "PR: skipped (push failed)"),
    ([ev("pr", ok=False, error="HTTP 401")], "PR: failed (HTTP 401)"),
    ([ev("pr", ok=True, number=4, url="", draft=False)], "PR: #4"),
    ([ev("pr_checks", result="none")], "Checks: none"),
    ([ev("pr_checks", result="timeout")], "Checks: timeout"),
    ([ev("merge", ok=False, reason="the repo requires an approving review; a person must approve and merge")],
     "Merge: not merged: the repo requires an approving review; a person must approve and merge"),
    ([ev("merge", ok=True)], "Merge: merged"),
    ([ev("deploy", ok=False, conclusion="failure")], "Deploy: failed: failure"),
])
def test_delivery_lines_single_step_variants(events, line):
    assert line in delivery_lines(delivery_info(events))


def test_build_status_has_a_delivery_field_and_status_md_is_unchanged():
    events = [ev("run_start", run_id="r1"), manager(), ev("feature_start", dt=3, index=1, total=3, id="f1", title="one")]
    plain = render_status_md(build_status(events, NOW, commits=2), TEMPLATE, "t", "10:00")
    with_delivery = events + [ev("build_check", dt=5, status="passed", cmd=["x"], tail=""),
                              ev("pr", dt=6, ok=True, number=1, url=PR_URL, draft=False),
                              ev("merge", dt=7, ok=True, sha="abc")]
    status = build_status(with_delivery, NOW, commits=2)
    assert status["delivery"]["pr"]["number"] == 1 and status["delivery"]["merge"]["sha"] == "abc"
    assert build_status(events, NOW)["delivery"]["build"] is None
    assert render_status_md(status, TEMPLATE, "t", "10:00") == plain  # status.md is a fixed slide format
    assert "PR" not in plain and "merge" not in plain.lower()


def test_status_carries_the_latest_deadline():
    now = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
    base = [{"ts": 1.0, "agent": "orchestrator", "kind": "run_start", "run_id": "r1"}]
    assert build_status(base, now)["deadline_ts"] is None
    events = [*base, {"ts": 2.0, "agent": "orchestrator", "kind": "budget", "deadline_ts": 500.0},
              {"ts": 3.0, "agent": "orchestrator", "kind": "run_resume"},
              {"ts": 4.0, "agent": "orchestrator", "kind": "budget", "deadline_ts": 900.0}]
    assert build_status(events, now)["deadline_ts"] == 900.0  # a resume's own deadline



def test_guardrails_summarise_every_gate():
    events = [
        {"kind": "env_guard", "removed": ["DATABASE_URL"], "kept": []},
        {"kind": "destructive_blocked", "hits": ["a.py:1 (drop-database)"]},
        {"kind": "revert", "reason": "destructive"}, {"kind": "revert", "reason": "regression"},
        {"kind": "revert", "reason": "protected_violation"},
        {"kind": "stack_try", "reason": "[stack] the destructive-operation guard refused 'dropdb x': drop-database"},
        {"kind": "secrets_found"}, {"kind": "standards_found"}, {"kind": "standards_waived"},
        {"kind": "security_found"}, {"kind": "security_skipped", "tool": "semgrep"},
        {"kind": "holdout_check", "failed": 1, "crashed": False}, {"kind": "holdout_check", "failed": 0},
        {"kind": "review", "approved": False}, {"kind": "review", "approved": True},
        {"kind": "review_uncited_dropped", "dropped": ["x", "y"]},
    ]
    g = guardrails(events)
    assert g["destructive"] == {"blocked": 1, "hits": ["a.py:1 (drop-database)"], "commands_refused": 1}
    assert g["secrets"] == {"blocked": 1}
    assert g["standards"] == {"blocked": 1, "waived": 1}
    assert g["security"]["blocked"] == 1 and g["security"]["skipped"] == ["semgrep"]
    assert g["tests"] == {"protected_files": 1, "regressions": 1, "holdout_failed": 1, "holdout_checks": 2}
    assert g["reviewer"] == {"reviews": 2, "rejections": 1, "uncited_dropped": 2, "capped": 0, "unavailable": 0}
    assert g["env"] == {"removed": ["DATABASE_URL"], "kept": []}
    assert g["reverts"] == {"destructive": 1, "regression": 1, "protected_violation": 1}


def test_usage_by_agent_sums_calls_tokens_and_model_time():
    events = [
        {"kind": "llm_call", "agent": "planner", "prompt_tokens": 100, "completion_tokens": 20, "latency_s": 1.5, "ok": True},
        {"kind": "llm_call", "agent": "coder", "prompt_tokens": 900, "completion_tokens": 100, "ok": True},
        {"kind": "llm_call", "agent": "planner", "latency_s": 0.5, "ok": False},
    ]
    usage = usage_by_agent(events)
    assert list(usage) == ["coder", "planner"]  # most tokens first
    assert usage["planner"] == {"calls": 2, "failed": 1, "tokens": 120, "seconds": 2.0}
    assert usage["coder"]["seconds"] is None  # Aider reports tokens, not time


def test_status_snapshot_carries_guardrails_and_usage():
    status = build_status([{"kind": "run_start", "ts": 0, "agent": "orchestrator"}], NOW)
    assert status["guardrails"]["destructive"]["blocked"] == 0
    assert status["usage_by_agent"] == {}


# ---- the approval step ----

def _asked(round_no=1, dt=1.0):
    return [ev("approval_requested", "manager", dt, digest="d1", round=round_no),
            ev("approval_wait", "manager", dt, digest="d1", timeout_s=1800, deadline_ts=NOW.timestamp() + 600)]


def test_an_open_approval_shows_in_the_status_and_on_the_floor():
    from factory.floor import floor_status
    status = build_status([ev("run_start", run_id="r"), *_asked()], NOW)
    assert status["approval"] == {"digest": "d1", "round": 1, "deadline_ts": NOW.timestamp() + 600}
    assert status["stuck_on"] == "waiting for approval of the plan, 10m left"
    assert floor_status(status) == "waiting_on_human"


@pytest.mark.parametrize("after", [
    ev("approval_done", "manager", 2.0, digest="d1", action="approve", by="Asha", note=""),
    ev("run_end", "orchestrator", 2.0, verdict="needs_input"),
    ev("run_resume", "orchestrator", 2.0),
])
def test_a_closed_approval_is_not_waiting(after):
    from factory.floor import floor_status
    status = build_status([ev("run_start", run_id="r"), *_asked(), after], NOW)
    assert status["approval"] is None and "approval" not in status["stuck_on"]
    assert floor_status(status) != "waiting_on_human"


def test_human_input_counts_decisions_on_plans():
    from factory.reporter import human_input_line
    events = [ev("run_start", run_id="r"), *_asked(),
              ev("approval_done", "manager", 2.0, digest="d1", action="change", by="", note="smaller"), *_asked(2, 3.0),
              ev("approval_done", "manager", 4.0, digest="d2", action="approve", by="Asha", note=""),
              ev("approval_done", "manager", 5.0, digest="d3", action="none", by="", note="")]
    info = build_status(events, NOW)["human_input"]
    assert human_input_line(info) == "Human input: 2 decisions on plans"


def test_a_new_plan_replaces_the_feature_list():
    events = [ev("run_start", run_id="r"),
              ev("manager", features=[{"id": "f1", "title": "Cart"}, {"id": "f2", "title": "Checkout"}]),
              ev("manager", dt=1.0, features=[{"id": "f1", "title": "Small cart"}])]
    assert build_status(events, NOW)["features"] == [{"id": "f1", "title": "Small cart", "status": "pending"}]
