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


# --- Task 11c: test-quality safeguards -------------------------------------------------

BROKEN_SETUP_TEST = "import calc\n\n\ndef test_mul():\n    factor = int('x')\n    assert calc.mul(2, factor) == 6\n"
WRONG_EXPECTATION = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 7\n"


def revision_reply(*pairs: tuple[str, str]) -> str:
    return json.dumps({"files": [{"path": p, "content": c} for p, c in pairs]})


def kinds(outcome: RunOutcome) -> list[str]:
    return [e["kind"] for e in events(outcome)]


def test_wrong_reason_tests_are_repaired(mini_repo, tmp_path):
    first = json.dumps({"files": [{"path": "tests/test_factory_broken.py", "content": BROKEN_SETUP_TEST}]})
    second = writer_reply(MUL_TEST)[0]
    llm = make_llm([APPROVED], writer=[first, second])
    seen: list[str] = []
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert outcome.verdict == "full_green"
    wrong = [e for e in events(outcome) if e["kind"] == "tests_wrong_reason"]
    assert len(wrong) == 1
    assert wrong[0]["attempt"] == 1
    (test_id, detail), = wrong[0]["tests"].items()
    assert test_id.endswith("test_factory_broken::test_mul")
    assert detail.startswith("ValueError")
    repo = outcome.paths.repo
    tests_commit = git_out(repo, "log", "--format=%H", "--grep=^factory: tests$").split()[0]
    assert "test_factory_broken" not in git_out(repo, "ls-tree", "-r", "--name-only", tests_commit)
    assert not (repo / "tests" / "test_factory_broken.py").exists()
    planner_prompts = [p for p in seen if "ValueError" in p]  # attempt 2 prompt carries the feedback
    assert planner_prompts and "test_mul" in planner_prompts[0] and "fix the test code" in planner_prompts[0].lower()
    assert [e["attempt"] for e in events(outcome) if e["kind"] == "tests_written"] == [1, 2]


def test_wrong_reason_on_every_attempt_means_no_valid_tests(mini_repo, tmp_path):
    bad = json.dumps({"files": [{"path": "tests/test_factory_broken.py", "content": BROKEN_SETUP_TEST}]})
    # a repeated path is fine: the previous attempt's file was removed
    outcome = run(mini_repo, tmp_path, make_llm([APPROVED], writer=[bad, bad, bad]), FakeCoder([add_mul]))
    assert kinds(outcome).count("tests_wrong_reason") == 3
    assert "no_valid_tests" in kinds(outcome)
    assert outcome.new_tests_total == 0


def test_mid_run_revision_unblocks(mini_repo, tmp_path):
    protected_before = (mini_repo / "tests" / "test_calc.py").read_bytes()
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))
    llm = make_llm([APPROVED], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    coder = FakeCoder([add_mul, noop, noop])
    outcome = run(mini_repo, tmp_path, llm, coder)
    assert outcome.verdict == "full_green"
    assert outcome.loops <= 3
    assert (outcome.new_tests_passed, outcome.new_tests_total) == (1, 1)
    repo = outcome.paths.repo
    assert (repo / "tests" / "test_calc.py").read_bytes() == protected_before
    assert "== 6" in (repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")
    assert kinds(outcome).count("tests_revised") == 1
    assert "tests_revision_rejected" not in kinds(outcome)
    assert "factory: tests revised" in subjects(repo)
    ev_revised = next(e for e in events(outcome) if e["kind"] == "tests_revised")
    assert ev_revised["new_passed"] == 1 and ev_revised["loop"] == 2
    # the revision is not a fix loop and the diff and failures were shown to the Test Writer
    assert [e["loop"] for e in events(outcome) if e["kind"] == "verify"] == [1, 2]


def test_revised_tests_become_protected_base(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", WRONG_EXPECTATION.replace("7", "6") + "\n\ndef test_other():\n    assert calc.mul(0, 5) == 1\n"))
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    tamper = write("tests/test_factory_mul.py", "def test_mul():\n    assert True\n")
    coder = FakeCoder([add_mul, noop, tamper, noop, noop])
    outcome = run(mini_repo, tmp_path, llm, coder)
    assert "tests_revised" in kinds(outcome)
    violations = [e for e in events(outcome) if e["kind"] == "revert" and e["reason"] == "protected_violation"]
    assert len(violations) == 1  # edits to the revised file are now protected
    assert "def test_other" in (outcome.paths.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")


def test_revision_prompt_contains_failures_and_coder_diff(mini_repo, tmp_path):
    seen: list[str] = []
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))
    llm = make_llm([APPROVED], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    run(mini_repo, tmp_path, llm, FakeCoder([add_mul, noop, noop]))
    prompt = next(p for p in seen if "Failures of your new tests" in p)
    assert "AssertionError" in prompt  # the failure detail
    assert "def mul(a, b)" in prompt  # the Coder's diff against the tests commit
    assert "calc.mul(2, 3) == 7" in prompt  # the current tests


def test_revision_happens_once_and_respects_protection(mini_repo, tmp_path):
    # the only revision attempts also edit tests/test_calc.py: never valid, so the schema rejects them
    bad = revision_reply(("tests/test_factory_mul.py", MUL_TEST), ("tests/test_calc.py", "def test_add():\n    pass\n"))
    protected_before = (mini_repo / "tests" / "test_calc.py").read_bytes()
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [bad, bad, bad])
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    repo = outcome.paths.repo
    assert outcome.loops == 5  # ran to the cap
    assert outcome.verdict == "partial"
    assert kinds(outcome).count("tests_revision_rejected") == 1  # at most one revision attempt per run
    assert "tests_revised" not in kinds(outcome)
    assert (repo / "tests" / "test_calc.py").read_bytes() == protected_before
    assert "== 7" in (repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")
    assert "factory: tests revised" not in subjects(repo)


def test_revision_rejected_if_it_breaks_collection(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", "def test_mul(:\n"))
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    rejected = [e for e in events(outcome) if e["kind"] == "tests_revision_rejected"]
    assert len(rejected) == 1
    assert "tests_revised" not in kinds(outcome)
    assert "== 7" in (outcome.paths.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")


def test_no_revision_when_some_new_test_passes(mini_repo, tmp_path):
    mixed = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n\n\ndef test_wrong():\n    assert calc.mul(2, 3) == 7\n"
    outcome = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(mixed)), FakeCoder([add_mul] + [noop] * 4))
    assert "tests_revised" not in kinds(outcome)
    assert "tests_revision_rejected" not in kinds(outcome)
    assert outcome.verdict == "partial"


def test_no_revision_when_coder_changed_nothing(mini_repo, tmp_path):
    # no source change means no evidence against the tests: nothing to show the Test Writer
    outcome = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(WRONG_EXPECTATION)), FakeCoder([noop] * 5))
    assert "tests_revised" not in kinds(outcome)
    assert "tests_revision_rejected" not in kinds(outcome)
    assert outcome.verdict == "no_progress"


def test_no_revision_when_old_suite_is_broken(mini_repo, tmp_path):
    breaks_old = write("calc.py", "def add(a, b): return 0\n" + "def mul(a, b): return a * b\n")
    outcome = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(WRONG_EXPECTATION)),
                  FakeCoder([breaks_old] * 5))
    assert "tests_revised" not in kinds(outcome)
    assert "tests_revision_rejected" not in kinds(outcome)


# --- final-review fixes: transient LLM errors must not void a run -----------------------


class FailingAgentLLM(FakeLLM):
    """FakeLLM whose given agent raises a transient provider error instead of replying."""

    def __init__(self, replies, failing_agent: str):
        super().__init__(replies)
        self.failing_agent = failing_agent

    def complete(self, alias, messages, agent):
        if agent == self.failing_agent:
            raise ConnectionError("provider down")
        return super().complete(alias, messages, agent)


def test_reviewer_outage_keeps_full_green(mini_repo, tmp_path):
    llm = FailingAgentLLM(
        {"analyst": ["Use pytest."], "planner": [json.dumps(PLAN)], "test_writer": writer_reply(MUL_TEST)},
        failing_agent="reviewer",
    )
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert outcome.verdict == "full_green"
    assert outcome.reviewer_approved is None
    unavailable = [e for e in events(outcome) if e["kind"] == "review_unavailable"]
    assert len(unavailable) == 1 and "provider down" in unavailable[0]["error"]
    assert subjects(outcome.paths.repo)[0] == "factory: green after loop 1"


def test_revision_llm_outage_is_rejected_not_fatal(mini_repo, tmp_path):
    llm = FailingAgentLLM(
        {"analyst": ["Use pytest."], "planner": [json.dumps(PLAN)], "test_writer": writer_reply(WRONG_EXPECTATION)},
        failing_agent="NONE",
    )
    real = llm.complete

    def complete(alias, messages, agent):
        if agent == "test_writer" and not llm.replies["test_writer"]:
            raise ConnectionError("provider down")
        return real(alias, messages, agent)

    llm.complete = complete
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    rejected = [e for e in events(outcome) if e["kind"] == "tests_revision_rejected"]
    assert len(rejected) == 1 and "provider down" in rejected[0]["reason"]
    assert outcome.verdict == "partial"
    assert "tests_revised" not in kinds(outcome)


# --- final-review fixes: run time budget ----------------------------------------------


def _clock(monkeypatch):
    from factory import orchestrator

    now = [0.0]
    monkeypatch.setattr(orchestrator, "_now", lambda: now[0])
    return now


def test_budget_stops_between_loops(mini_repo, tmp_path, monkeypatch):
    now = _clock(monkeypatch)
    settings = settings_for(mini_repo, tmp_path)
    settings.feature_budget_s = 100

    def slow_noop(repo):
        now[0] += 150  # one coder call eats the whole budget

    coder = FakeCoder([slow_noop, noop, noop])
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    outcome = run_pipeline(request, settings, llm=make_llm([]), coder=coder, run_id="r1", start_reporter=False)
    assert len(coder.feedbacks) == 1  # no second loop
    assert outcome.loops == 1
    assert outcome.verdict == "no_progress"
    [ev] = [e for e in events(outcome) if e["kind"] == "budget_exceeded"]
    assert ev["where"] == "before_loop" and ev["budget_s"] == 100


def test_budget_stops_between_tasks_and_discards_partial_work(mini_repo, tmp_path, monkeypatch):
    now = _clock(monkeypatch)
    settings = settings_for(mini_repo, tmp_path)
    settings.feature_budget_s = 100
    two_tasks = {**PLAN, "tasks": [
        {"id": "t1", "description": "add mul", "files": ["calc.py"]},
        {"id": "t2", "description": "polish", "files": ["calc.py"]},
    ]}
    llm = make_llm([])
    llm.replies["planner"] = [json.dumps(two_tasks)]

    def slow_add_mul(repo):
        add_mul(repo)
        now[0] += 150

    coder = FakeCoder([slow_add_mul, noop])
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    outcome = run_pipeline(request, settings, llm=llm, coder=coder, run_id="r1", start_reporter=False)
    assert len(coder.feedbacks) == 1  # second task never ran
    assert [e["where"] for e in events(outcome) if e["kind"] == "budget_exceeded"] == ["between_tasks"]
    assert outcome.verdict == "no_progress"
    assert "def mul" not in (outcome.paths.repo / "calc.py").read_text(encoding="utf-8")  # reset to checkpoint


def test_default_feature_budget_is_forty_minutes():
    assert Settings().feature_budget_s == 2400  # the 40 min is now per feature


def test_every_pytest_run_uses_test_timeout_not_coder_timeout(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    seen: list[int] = []
    real = orchestrator.run_tests

    def spy(repo, cmd, junit, timeout_s=900):
        seen.append(timeout_s)
        return real(repo, cmd, junit, timeout_s)

    monkeypatch.setattr(orchestrator, "run_tests", spy)
    settings = settings_for(mini_repo, tmp_path)
    settings.test_timeout_s, settings.coder_timeout_s = 123, 7
    request = tmp_path / "add-mul.md"
    request.write_text("Add mul", encoding="utf-8")
    outcome = run_pipeline(request, settings, llm=make_llm([APPROVED]), coder=FakeCoder([add_mul]),
                           run_id="r1", start_reporter=False)
    assert outcome.verdict == "full_green"
    assert seen and set(seen) == {123}


# --- final-review fixes: stricter acceptance of the mid-run revision ---------------------

TWO_WRONG = (
    "import calc\n\n\n"
    "def test_mul():\n    assert calc.mul(2, 3) == 7\n\n\n"
    "def test_mul_zero():\n    assert calc.mul(0, 3) == 1\n"
)


def test_revision_with_fewer_tests_is_rejected(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))  # one test instead of two
    llm = make_llm([], writer=writer_reply(TWO_WRONG) + [revised])
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    [rejected] = [e for e in events(outcome) if e["kind"] == "tests_revision_rejected"]
    assert "fewer new tests" in rejected["reason"]
    assert "tests_revised" not in kinds(outcome)
    assert outcome.new_tests_total == 2
    assert "== 7" in (outcome.paths.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")


def test_revision_adding_skip_marker_is_rejected(mini_repo, tmp_path):
    skipping = (
        "import calc\nimport pytest\n\n\n"
        "def test_mul():\n    assert calc.mul(2, 3) == 6\n\n\n"
        "def test_mul_zero():\n    assert calc.mul(0, 3) == 0\n\n\n"
        "@pytest.mark.skip(reason='later')\ndef test_mul_neg():\n    assert calc.mul(-1, 3) == 1\n"
    )
    revised = revision_reply(("tests/test_factory_mul.py", skipping))  # 2 collected tests + 1 skipped
    llm = make_llm([], writer=writer_reply(TWO_WRONG) + [revised])
    outcome = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    [rejected] = [e for e in events(outcome) if e["kind"] == "tests_revision_rejected"]
    assert "skip/xfail" in rejected["reason"]
    assert "tests_revised" not in kinds(outcome)
    assert "pytest.mark.skip" not in (outcome.paths.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")


def test_start_reporter_passes_status_settings(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **kw: seen.append(cmd))
    settings = settings_for(mini_repo, tmp_path).model_copy(
        update={"status_interval_s": 42, "team_name": "agent-grid", "status_export_path": tmp_path / "x.md"})
    orchestrator._start_reporter(settings, tmp_path / "run")
    cmd = seen[0]
    assert cmd[cmd.index("--interval") + 1] == "42"
    assert cmd[cmd.index("--team") + 1] == "agent-grid"
    assert cmd[cmd.index("--export") + 1] == str(tmp_path / "x.md")
    plain = settings_for(mini_repo, tmp_path).model_copy(update={"status_export_path": None})
    orchestrator._start_reporter(plain, tmp_path / "run")
    assert "--export" not in seen[1]
