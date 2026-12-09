import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from factory.config import Settings
from factory.events import RunLog
from factory.orchestrator import RunOutcome, run_pipeline
from factory.workspace import head
from tests.conftest import _git
from tests.fakes import FakeCoder, FakeLLM

CHECKLIST = Path(__file__).resolve().parent.parent / "checklists" / "standards.md"

PLAN = {
    "summary": "Add mul",
    "acceptance_criteria": ["calc.mul(2, 3) == 6"],
    "tasks": [{"id": "t1", "description": "add mul to calc.py", "files": ["calc.py"]}],
    "test_plan": ["test mul"],
    "assumptions": [],
}
MUL_TEST = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n"
APPROVED = json.dumps({"approved": True, "required_changes": []})
REJECTED = json.dumps({"approved": False, "required_changes": ["add a docstring"]})

ADD = "def add(a, b): return a + b\n"
ADD_MUL = ADD + "def mul(a, b): return a * b\n"


def writer_reply(*contents: str) -> list[str]:
    return [
        json.dumps({"files": [{"path": "tests/test_factory_mul.py", "content": c}]}) for c in contents
    ]


def write(rel: str, text: str) -> Callable[[Path], None]:
    def edit(repo: Path) -> None:
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")

    return edit


add_mul = write("calc.py", ADD_MUL)
noop: Callable[[Path], None] = lambda repo: None  # noqa: E731


def make_llm(reviews: list[str], writer: list[str] | None = None) -> FakeLLM:
    return FakeLLM(
        {
            "analyst": ["Use pytest."],
            "planner": [json.dumps(PLAN)],
            "test_writer": writer or writer_reply(MUL_TEST),
            "reviewer": reviews,
        }
    )


def settings_for(mini_repo: Path, tmp_path: Path) -> Settings:
    return Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo, checklist=CHECKLIST)


def run(mini_repo: Path, tmp_path: Path, llm: FakeLLM, coder: FakeCoder) -> RunOutcome:
    request = tmp_path / "add-mul.md"
    request.write_text("Add a mul function to calc.py", encoding="utf-8")
    return run_pipeline(request, settings_for(mini_repo, tmp_path), llm=llm, coder=coder, run_id="r1", start_reporter=False)


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def subjects(repo: Path) -> list[str]:
    return git_out(repo, "log", "--format=%s").splitlines()


def events(outcome: RunOutcome) -> list[dict]:
    return RunLog(outcome.paths.events).read()


def test_full_green_first_loop(mini_repo, tmp_path):
    before = (head(mini_repo), git_out(mini_repo, "status", "--porcelain"))
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert outcome.verdict == "full_green"
    assert outcome.loops == 1
    assert outcome.new_tests_passed == outcome.new_tests_total == 1
    assert outcome.reviewer_approved is True
    assert subjects(outcome.paths.repo)[0] == "factory: green after loop 1"
    assert outcome.final_sha == head(outcome.paths.repo)
    assert json.loads(outcome.paths.plan.read_text(encoding="utf-8"))["summary"] == "Add mul"
    # the original repo is untouched
    assert (head(mini_repo), git_out(mini_repo, "status", "--porcelain")) == before
    kinds = [e["kind"] for e in events(outcome)]
    for kind in ("run_start", "context", "baseline", "plan", "tests_written", "loop_start", "coder",
                 "verify", "checkpoint", "review", "run_end"):
        assert kind in kinds, kind
    end = events(outcome)[-1]
    assert (end["kind"], end["verdict"], end["loops"], end["final_sha"]) == (
        "run_end", "full_green", 1, outcome.final_sha,
    )


def test_regression_reverts_to_checkpoint(mini_repo, tmp_path):
    broken = write("calc.py", "def add(a, b): return 0\n")
    coder = FakeCoder([broken, add_mul])
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert outcome.verdict == "full_green"
    assert outcome.loops == 2
    repo = outcome.paths.repo
    assert subjects(repo) == ["factory: green after loop 2", "factory: tests", "initial"]
    assert "return 0" not in git_out(repo, "log", "-p")
    assert "Failed tests" in (coder.feedbacks[1] or "")
    assert "revert" in [e["kind"] for e in events(outcome)]


def test_protected_violation_reverted(mini_repo, tmp_path):
    baseline = (mini_repo / "tests" / "test_calc.py").read_bytes()
    tamper = write("tests/test_calc.py", "def test_add():\n    assert True\n")
    coder = FakeCoder([tamper, add_mul])
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert outcome.verdict == "full_green"
    assert outcome.loops == 2
    assert (outcome.paths.repo / "tests" / "test_calc.py").read_bytes() == baseline
    assert "Protected files changed" in (coder.feedbacks[1] or "")


def test_cap_reached_keeps_last_checkpoint(mini_repo, tmp_path):
    coder = FakeCoder([noop] * 5)
    outcome = run(mini_repo, tmp_path, make_llm([]), coder)
    assert outcome.verdict == "no_progress"
    assert outcome.loops == 5
    assert outcome.new_tests_passed == 0
    assert outcome.new_tests_total == 1
    repo = outcome.paths.repo
    assert subjects(repo)[0] == "factory: tests"
    assert head(repo) == outcome.final_sha
    assert "calc.mul" in (repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")


def test_partial_when_checkpoint_advanced(mini_repo, tmp_path):
    # new tests: one passes after the edit, one never does
    two = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n\n\ndef test_div():\n    assert calc.div(6, 3) == 2\n"
    coder = FakeCoder([add_mul] + [noop] * 4)
    outcome = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(two)), coder)
    assert outcome.verdict == "partial"
    assert (outcome.new_tests_passed, outcome.new_tests_total) == (1, 2)
    assert subjects(outcome.paths.repo)[0] == "factory: green after loop 1"


def test_reviewer_rejection_loops(mini_repo, tmp_path):
    coder = FakeCoder([add_mul, noop])
    outcome = run(mini_repo, tmp_path, make_llm([REJECTED, APPROVED]), coder)
    assert outcome.verdict == "full_green"
    assert outcome.loops == 2
    assert "Reviewer requires" in (coder.feedbacks[1] or "")
    assert "add a docstring" in (coder.feedbacks[1] or "")


def test_baseline_red_stops(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_red.py").write_text("def test_red():\n    assert False\n", encoding="utf-8")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "red")
    coder = FakeCoder([])
    outcome = run(mini_repo, tmp_path, make_llm([]), coder)
    assert outcome.verdict == "baseline_red"
    assert coder.feedbacks == []
    assert outcome.loops == 0
    assert events(outcome)[-1]["verdict"] == "baseline_red"


def test_test_writer_repair(mini_repo, tmp_path):
    writer = writer_reply("def test_mul(:\n", MUL_TEST)
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer), FakeCoder([add_mul]))
    assert outcome.verdict == "full_green"
    repo = outcome.paths.repo
    tests_commit = git_out(repo, "log", "--format=%H", "--grep=^factory: tests$").split()[0]
    content = git_out(repo, "show", f"{tests_commit}:tests/test_factory_mul.py")
    assert "calc.mul(2, 3)" in content
    assert "def test_mul(:" not in git_out(repo, "log", "-p")
    assert [e["attempt"] for e in events(outcome) if e["kind"] == "tests_written"] == [1, 2]


def test_no_valid_tests_is_logged(mini_repo, tmp_path):
    bad = "def test_mul(:\n"
    writer = writer_reply(bad, bad, bad)
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer), FakeCoder([add_mul]))
    assert "no_valid_tests" in [e["kind"] for e in events(outcome)]
    assert outcome.new_tests_total == 0


def test_new_tests_already_pass_warns(mini_repo, tmp_path):
    passing = "def test_trivial():\n    assert True\n"
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(passing)), FakeCoder([noop]))
    assert "new_tests_already_pass" in [e["kind"] for e in events(outcome)]


def test_unexpected_error_logs_run_end_and_reraises(mini_repo, tmp_path):
    llm = FakeLLM({"analyst": ["x"]})  # planner has no reply: AssertionError
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    settings = settings_for(mini_repo, tmp_path)
    try:
        run_pipeline(request, settings, llm=llm, coder=FakeCoder([]), run_id="r1", start_reporter=False)
    except AssertionError:
        pass
    else:
        raise AssertionError("expected the pipeline to re-raise")
    end = RunLog(settings.runs_root / "r1" / "events.jsonl").read()[-1]
    assert end["kind"] == "run_end"
    assert end["verdict"] == "error"
    assert "planner" in end["error"]


def test_pristine_change_is_error(mini_repo, tmp_path):
    def touch_target(repo: Path) -> None:
        (mini_repo / "stray.txt").write_text("oops", encoding="utf-8")
        add_mul(repo)

    outcome = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([touch_target]))
    assert outcome.verdict == "error"
    assert "pristine_changed" in [e["kind"] for e in events(outcome)]
    assert events(outcome)[-1]["verdict"] == "error"


class RaisingCoder(FakeCoder):
    """Applies the scripted edit, then raises (a coder crashing mid-task)."""

    def run(self, task, plan, repo, feedback):
        super().run(task, plan, repo, feedback)
        raise RuntimeError("coder blew up")


def test_exception_in_fix_loop_resets_to_checkpoint(mini_repo, tmp_path):
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    settings = settings_for(mini_repo, tmp_path)
    try:
        run_pipeline(request, settings, llm=make_llm([APPROVED]), coder=RaisingCoder([add_mul]),
                     run_id="r1", start_reporter=False)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected the pipeline to re-raise")
    repo = settings.runs_root / "r1" / "repo"
    assert git_out(repo, "status", "--porcelain") == ""  # half-applied edit was discarded
    assert "def mul" not in (repo / "calc.py").read_text(encoding="utf-8")
    assert subjects(repo)[0] == "factory: tests"
    run_ends = [e for e in RunLog(settings.runs_root / "r1" / "events.jsonl").read() if e["kind"] == "run_end"]
    assert len(run_ends) == 1 and run_ends[0]["verdict"] == "error"
    assert (settings.runs_root / "r1" / "report.md").exists()


def test_run_writes_report_and_status_and_reporter_exits(mini_repo, tmp_path, monkeypatch):
    started = []
    real_popen = subprocess.Popen

    def spy(cmd, *a, **kw):
        proc = real_popen(cmd, *a, **kw)
        if "factory.reporter" in cmd:
            started.append((cmd, kw["env"], proc))
        return proc

    monkeypatch.setattr(subprocess, "Popen", spy)
    monkeypatch.setenv("GROQ_API_KEY", "gsk_should_not_leak")
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    settings = settings_for(mini_repo, tmp_path)
    outcome = run_pipeline(request, settings, llm=make_llm([APPROVED]), coder=FakeCoder([add_mul]), run_id="r1")
    assert outcome.verdict == "full_green"
    assert len(started) == 1
    cmd, env, proc = started[0]
    assert cmd[:3] == [sys.executable, "-m", "factory.reporter"]
    assert not any(k.upper().endswith("_API_KEY") for k in env)
    assert proc.poll() is not None  # no orphan
    assert "full_green" in outcome.paths.report.read_text(encoding="utf-8")
    latest = json.loads((settings.runs_root / "latest-status.json").read_text(encoding="utf-8"))
    assert latest["verdict"] == "full_green"


def _boom(*a, **kw):
    raise OSError("reporter disk trouble")


def test_reporter_failures_do_not_change_verdict(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    monkeypatch.setattr(orchestrator, "write_status", _boom)
    monkeypatch.setattr(orchestrator, "write_report", _boom)
    monkeypatch.setattr(orchestrator, "_start_reporter", _boom)
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    outcome = run_pipeline(request, settings_for(mini_repo, tmp_path), llm=make_llm([APPROVED]),
                           coder=FakeCoder([add_mul]), run_id="r1")  # start_reporter=True on purpose
    assert outcome.verdict == "full_green"
    errors = [e["what"] for e in events(outcome) if e["kind"] == "reporter_error"]
    assert errors == ["start", "report", "status"]


def test_reporter_failures_do_not_mask_pipeline_error(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    monkeypatch.setattr(orchestrator, "write_status", _boom)
    monkeypatch.setattr(orchestrator, "write_report", _boom)
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    try:
        run_pipeline(request, settings_for(mini_repo, tmp_path), llm=FakeLLM({"analyst": ["x"]}),
                     coder=FakeCoder([]), run_id="r1", start_reporter=False)
    except AssertionError as exc:
        assert "planner" in str(exc)  # the real error, not the OSError from the reporter
    else:
        raise AssertionError("expected the pipeline to re-raise")


def test_failing_reset_does_not_mask_original_error(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    real_reset = orchestrator.reset_hard
    state = {"armed": False}

    class ArmingCoder(RaisingCoder):
        def run(self, task, plan, repo, feedback):
            state["armed"] = True  # from here on every reset fails
            return super().run(task, plan, repo, feedback)

    def failing_reset(repo, sha):
        if state["armed"]:
            raise RuntimeError("reset exploded")
        real_reset(repo, sha)

    monkeypatch.setattr(orchestrator, "reset_hard", failing_reset)
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    settings = settings_for(mini_repo, tmp_path)
    try:
        run_pipeline(request, settings, llm=make_llm([APPROVED]), coder=ArmingCoder([add_mul]),
                     run_id="r1", start_reporter=False)
    except RuntimeError as exc:
        assert str(exc) == "coder blew up"
    else:
        raise AssertionError("expected the pipeline to re-raise")
    kinds = [e["kind"] for e in RunLog(settings.runs_root / "r1" / "events.jsonl").read()]
    assert "reset_failed" in kinds
