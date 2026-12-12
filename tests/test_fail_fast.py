"""Fail fast on provider errors, compile errors fixed in the Coder's session, and run observability."""

import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from factory import orchestrator, typecheck
from factory.coders.aider_coder import AiderCoder, lint_args
from factory.coders.base import PROVIDER_ERROR, CoderResult
from factory.config import Settings, load_settings
from factory.events import RunLog
from factory.ledger import feature_tests
from factory.llm import served_by
from factory.proc import ProcessOutcome, run_with_timeout
from factory.reporter import build_status
from factory.schemas import Plan, Task
from factory.verifier import TestResult, compact_output, summarize_failures
from tests.fakes import FakeCoder
from tests.test_orchestrator import APPROVED, add_mul, feature, make_fc, make_llm, settings_for, write

TASK = Task(id="t1", description="add mul", files=["calc.py"])
PLAN = Plan(summary="s", acceptance_criteria=["a"], tasks=[TASK], test_plan=["t"], assumptions=[])
TOO_LARGE = ("litellm.RateLimitError: RateLimitError: OpenAIException - Request too large for model "
             "`openai/gpt-oss-120b` on tokens per minute (TPM): Limit 8000, Requested 8743")


# --- the process runner stops at a matching line ------------------------------------------------------------------


def test_watched_process_is_stopped_at_the_first_matching_line():
    script = "import time\nprint('working', flush=True)\nprint('litellm.RateLimitError: slow down', flush=True)\n" \
             "time.sleep(30)\nprint('never')\n"
    started = time.monotonic()
    out = run_with_timeout([sys.executable, "-c", script], env=None, timeout=25, abort_on=PROVIDER_ERROR)
    assert time.monotonic() - started < 20
    assert out.aborted == "litellm.RateLimitError: slow down"
    assert not out.timed_out and "working" in out.output and "never" not in out.output


def test_watched_process_without_a_match_runs_to_the_end():
    out = run_with_timeout([sys.executable, "-c", "print('a rate limit of 10 per minute'); raise SystemExit(3)"],
                           env=None, timeout=25, abort_on=PROVIDER_ERROR)
    assert (out.returncode, out.aborted, out.timed_out) == (3, "", False)
    assert "a rate limit of 10 per minute" in out.output


def test_watched_process_still_times_out():
    out = run_with_timeout([sys.executable, "-c", "import time; time.sleep(30)"], env=None, timeout=1,
                           abort_on=PROVIDER_ERROR)
    assert out.timed_out and out.returncode is None


def test_provider_error_pattern_reads_aider_error_lines_only():
    assert PROVIDER_ERROR.search(TOO_LARGE)
    assert PROVIDER_ERROR.search("litellm.BadRequestError: OpenAIException - Error code: 413 - request too large")
    assert PROVIDER_ERROR.search("The API provider has rate limited you. Try again later or check your quotas.")
    assert not PROVIDER_ERROR.search("    # a rate limit of 10 requests per minute (429 when exceeded)")
    assert not PROVIDER_ERROR.search("litellm.APIConnectionError: connection reset by peer")


# --- the Aider coder ----------------------------------------------------------------------------------------------


def _aider(monkeypatch, tmp_path, outcome: ProcessOutcome, settings: Settings | None = None, repo: Path | None = None):
    captured: dict = {}

    def run(cmd, env, timeout, cwd=None, abort_on=None):
        captured.update(cmd=cmd, env=env, abort_on=abort_on)
        return outcome

    monkeypatch.setattr("factory.coders.aider_coder.run_with_timeout", run)
    log = RunLog(tmp_path / "events.jsonl")
    result = AiderCoder(settings or Settings(), log).run(TASK, PLAN, repo or tmp_path, None)
    return result, captured, log.read()


def test_aider_stopped_on_a_provider_error_reports_it_and_counts_a_rate_limit(monkeypatch, tmp_path):
    outcome = ProcessOutcome(returncode=1, output="Applied edit\n" + TOO_LARGE + "\n", timed_out=False,
                             aborted=TOO_LARGE)
    result, captured, events = _aider(monkeypatch, tmp_path, outcome)
    assert captured["abort_on"] is PROVIDER_ERROR
    assert captured["env"]["PYTHONUNBUFFERED"] == "1"
    assert result.provider_error == TOO_LARGE and not result.ok and not result.timed_out
    failed = [e for e in events if e["kind"] == "llm_call" and e.get("ok") is False]
    assert len(failed) == 1 and "Request too large" in failed[0]["error"]
    coder = events[-1]
    assert coder["kind"] == "coder" and coder["provider_error"] == TOO_LARGE
    assert build_status(events, now=__import__("datetime").datetime.now())["rate_limited"] == 1


def test_aider_counts_provider_errors_it_got_past(monkeypatch, tmp_path):
    output = ("litellm.RateLimitError: rate limit\nRetrying in 0.2 seconds...\nApplied edit\n"
              "Tokens: 1k sent, 100 received.\n")
    result, _, events = _aider(monkeypatch, tmp_path, ProcessOutcome(returncode=0, output=output, timed_out=False))
    assert result.ok and result.provider_error == ""
    calls = [e for e in events if e["kind"] == "llm_call"]
    assert sorted(c["ok"] for c in calls) == [False, True]


def test_aider_map_tokens_come_from_settings(monkeypatch, tmp_path):
    _, captured, _ = _aider(monkeypatch, tmp_path, ProcessOutcome(returncode=0, output="", timed_out=False),
                            Settings(coder_map_tokens=512))
    cmd = captured["cmd"]
    assert cmd[cmd.index("--map-tokens") + 1] == "512"


def test_typescript_repo_gets_the_type_check_as_aiders_lint_command(monkeypatch, tmp_path):
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    _, captured, _ = _aider(monkeypatch, tmp_path, ProcessOutcome(returncode=0, output="", timed_out=False))
    cmd = captured["cmd"]
    lint = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--lint-cmd"]
    assert [entry.split(":", 1)[0] for entry in lint] == ["typescript", "tsx"]
    assert all(entry.endswith("-m factory.typecheck") for entry in lint)
    assert cmd[-1:] == TASK.files  # the task files still come last


def test_no_lint_command_without_tsconfig_or_when_switched_off(tmp_path):
    assert lint_args(tmp_path) == []
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    assert lint_args(tmp_path, enabled=False) == []
    assert lint_args(tmp_path)[0] == "--lint-cmd"


# --- the type check Aider runs ------------------------------------------------------------------------------------

TSC_OUT = """src/shipping.ts(3,10): error TS2300: Duplicate identifier 'cost'.
  The first declaration is here.
tests/shipping.test.ts(1,22): error TS2306: File '/run/repo/src/shipping.ts' is not a module.
tests/shipping.test.ts(2,1): error TS2305: Module '"../src/cart"' has no exported member 'total'.
src/other.ts(1,1): error TS1005: ';' expected.
"""


def test_type_check_keeps_only_errors_in_or_about_the_edited_file():
    found = typecheck.errors_for(TSC_OUT, ["src/shipping.ts"])
    assert found.splitlines() == TSC_OUT.splitlines()[:3]


def test_type_check_exit_codes(monkeypatch, tmp_path):
    monkeypatch.setattr(typecheck, "tsc_command", lambda repo: ["tsc"])
    monkeypatch.setattr(typecheck.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(stdout=TSC_OUT, stderr="", returncode=2))
    assert typecheck.main(["src/shipping.ts"], tmp_path) == 1
    assert typecheck.main(["src/clean.ts"], tmp_path) == 0  # errors elsewhere are not the edit's fault
    monkeypatch.setattr(typecheck, "tsc_command", lambda repo: None)
    assert typecheck.main(["src/shipping.ts"], tmp_path) == 0  # no tsc: never block the Coder

    def boom(*a, **kw):
        raise subprocess.TimeoutExpired("tsc", 1)

    monkeypatch.setattr(typecheck, "tsc_command", lambda repo: ["tsc"])
    monkeypatch.setattr(typecheck.subprocess, "run", boom)
    assert typecheck.main(["src/shipping.ts"], tmp_path) == 0


# --- shorter feedback ---------------------------------------------------------------------------------------------


def test_feedback_drops_colour_codes_and_repeated_lines():
    error = "src/shipping.ts(1,1): error TS2306: File is not a module."
    output = "\n".join(["\x1b[31mFAIL\x1b[0m tests/a.test.ts", error, "  ]", "FAIL tests/b.test.ts", error, "  ]"])
    assert compact_output(output) == "\n".join(["FAIL tests/a.test.ts", error, "  ]", "FAIL tests/b.test.ts", "  ]"])
    text = summarize_failures(TestResult(passed=set(), failed={"a"}, crashed=False, output=output))
    assert text.count(error) == 1 and "\x1b" not in text


# --- the loop: provider errors, revert note, reports per pass ------------------------------------------------------


class ProviderFailingCoder(FakeCoder):
    """FakeCoder whose first `failures` calls stop on a provider error (after making an edit that must be undone)."""

    def __init__(self, edits, failures: int):
        super().__init__(edits)
        self.failures = failures

    def run(self, task, plan, repo, feedback):
        result = super().run(task, plan, repo, feedback)
        if self.failures:
            self.failures -= 1
            return CoderResult(ok=False, timed_out=False, log_tail="", provider_error=TOO_LARGE)
        return result


def test_provider_error_reverts_waits_and_the_next_loop_goes_on(mini_repo, tmp_path, monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(orchestrator, "_sleep", slept.append)
    coder = ProviderFailingCoder([write("half.py", "x = 1\n"), add_mul], failures=1)
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    out = feature(fc)
    assert out.status == "done" and out.loops == 2
    assert slept == [60]
    events = fc.log.read()
    revert = next(e for e in events if e["kind"] == "revert")
    assert revert["reason"] == "provider_error" and revert["error"] == TOO_LARGE
    assert not any(e["kind"] == "verify" and e.get("loop") == 1 for e in events)  # nothing to verify
    assert "These files you created no longer exist: half.py." in (coder.feedbacks[1] or "")


def test_provider_errors_in_a_row_end_the_feature(mini_repo, tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "_sleep", lambda s: None)
    settings = settings_for(mini_repo, tmp_path, provider_error_cap=2)
    coder = ProviderFailingCoder([add_mul, add_mul], failures=2)
    fc = make_fc(mini_repo, tmp_path, make_llm([]), coder, settings=settings)
    out = feature(fc)
    assert out.status == "failed" and out.loops == 2
    assert "model provider failed 2 times in a row" in out.summary
    assert [e["kind"] for e in fc.log.read()].count("provider_wait") == 1


def test_wait_never_runs_past_the_feature_deadline(mini_repo, tmp_path, monkeypatch):
    slept: list[float] = []
    now = [0.0]
    monkeypatch.setattr(orchestrator, "_now", lambda: now[0])
    monkeypatch.setattr(orchestrator, "_sleep", slept.append)
    coder = ProviderFailingCoder([add_mul, add_mul], failures=1)
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    feature(fc, deadline=20.0)
    assert slept == [20.0]


def test_a_regression_revert_tells_the_coder_its_change_was_undone(mini_repo, tmp_path):
    broken = write("calc.py", "def add(a, b): return 0\n")
    coder = FakeCoder([broken, add_mul])
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert feature(fc).status == "done"
    assert coder.feedbacks[0] is None
    assert (coder.feedbacks[1] or "").startswith("## Tests that passed before")  # the problem first, then the revert
    assert "Your previous change was undone" in coder.feedbacks[1]
    assert "no longer exist" not in coder.feedbacks[1]  # calc.py still exists, at the checkpoint's version


def test_a_second_pass_keeps_the_first_pass_reports(mini_repo, tmp_path):
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    first = fc.run_dir / "junit" / "f1"
    first.mkdir(parents=True)
    (first / "baseline.xml").write_text("<testsuites/>", encoding="utf-8")
    (first / "loop-1.xml").write_text("<testsuites/>", encoding="utf-8")
    feature(fc)
    names = {p.name for p in first.glob("*.xml")}
    assert {"baseline.xml", "loop-1.xml", "pass2-baseline.xml", "pass2-loop-1.xml"} <= names
    assert (first / "loop-1.xml").read_text(encoding="utf-8") == "<testsuites/>"


def _junit(*cases: tuple[str, bool]) -> str:
    body = "".join(f'<testcase classname="tests.t" name="{n}">' + ("" if ok else "<failure/>") + "</testcase>"
                   for n, ok in cases)
    return f'<testsuites><testsuite name="s">{body}</testsuite></testsuites>'


def test_ledger_never_reads_a_later_pass_baseline_as_the_result(tmp_path):
    folder = tmp_path / "junit" / "f1"
    folder.mkdir(parents=True)
    (folder / "baseline.xml").write_text(_junit(("test_old", True)), encoding="utf-8")
    (folder / "loop-2.xml").write_text(_junit(("test_old", True), ("test_new", True)), encoding="utf-8")
    time.sleep(0.05)
    (folder / "pass2-baseline.xml").write_text(_junit(("test_old", True)), encoding="utf-8")
    assert feature_tests(tmp_path, "f1") == [("tests.t::test_new", True)]


# --- which model answered -----------------------------------------------------------------------------------------


def test_served_by_reads_the_model_and_the_proxy_headers():
    resp = SimpleNamespace(model="planner")  # the proxy echoes the alias here
    headers = {"x-litellm-model-name": "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
               "x-litellm-attempted-fallbacks": "1", "x-litellm-attempted-retries": "0"}
    assert served_by(resp, headers) == {"model": "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
                                        "fallbacks": 1, "retries": 0}
    assert served_by(resp, {}) == {}


def test_factory_toml_has_the_fail_fast_settings():
    s = load_settings(Path(__file__).resolve().parent.parent / "factory.toml")
    assert (s.coder_map_tokens, s.provider_wait_s, s.provider_error_cap, s.coder_typecheck) == (512, 60, 3, True)


# ---- setup_errors (new test files the feature can never make type-check) ----

TURBO_OUT = """\
@lede/frontend:typecheck: > tsc --noEmit
@lede/frontend:typecheck: src/stores/factory_view_holdout.test.ts(1,42): error TS2591: Cannot find name 'node:fs'. \
Do you need to install type definitions for node?
@lede/frontend:typecheck: src/stores/factory_view_holdout.test.ts(2,1): error TS2307: Cannot find module \
'node:path' or its corresponding type declarations.
@lede/frontend:typecheck: src/stores/factory_view.test.ts(3,10): error TS2305: Module '"./ui.store"' has no \
exported member 'DEFAULT_VIEW'.
@lede/frontend:typecheck: src/stores/factory_view.test.ts(4,1): error TS2582: Cannot find name 'describe'. Do you \
need to install type definitions for a test runner?
@lede/frontend:typecheck: src/other.ts(1,1): error TS2591: Cannot find name 'process'.
@lede/frontend:typecheck: src/stores/factory_view.test.ts(5,1): error TS2307: Cannot find module './viewMode'.
"""
FILES = ["packages/frontend/src/stores/factory_view_holdout.test.ts", "packages/frontend/src/stores/factory_view.test.ts"]


def test_setup_errors_keeps_only_type_setup_errors_in_the_new_test_files():
    found = typecheck.setup_errors(TURBO_OUT, FILES)
    assert [line.split(": error ")[1][:6] for line in found] == ["TS2591", "TS2307", "TS2582"]
    assert all(line.startswith("src/stores/factory_view") for line in found)  # turbo's prefix is gone
    # a missing export or module is the missing feature: the Coder adds it, so it is never flagged
    assert not any("DEFAULT_VIEW" in line or "./viewMode" in line for line in found)


def test_setup_errors_matches_files_by_path_suffix_only():
    assert typecheck.setup_errors(TURBO_OUT, ["packages/frontend/src/other.test.ts"]) == []
    assert typecheck.setup_errors(TURBO_OUT, ["src/other.ts"]) == ["src/other.ts(1,1): error TS2591: Cannot find name 'process'."]
