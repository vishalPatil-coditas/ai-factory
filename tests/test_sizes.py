"""The size of a run (factory/sizes.py): fix, standard or large, chosen once at the start."""

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import cli, runner
from factory.changes import list_changes, submit_change
from factory.config import Settings, load_settings
from factory.sizes import SIZES, apply_size
from factory.state import load_state
from tests.fakes import FakeCoder, FakeLLM
from tests.test_approval_gate import APPROVE, Person, report
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures,
    baseline,
    done,
    events_of,
    make_hooks,
    manager_json,
    problem,
    raising,
    settings,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FROM_THE_TABLE = {"max_features", "run_budget_s", "feature_budget_s", "approval"}


def of_table(s: Settings) -> tuple:
    return s.max_features, s.run_budget_s, s.feature_budget_s, s.approval


def sized(settings, size, **overrides):  # noqa: F811
    """The settings as `factory run --size SIZE ...` leaves them."""
    runner.apply_overrides(settings, {"size": size, **overrides})
    return settings


def run(problem, source, settings, feats, *, manager, llm=None, overrides=None, **hooks):  # noqa: F811
    settings.approval_timeout_s = 0  # a gate that is on by mistake fails at once instead of waiting for a person
    return runner.run_problem(problem, str(source), settings, llm=llm or FakeLLM({"manager": manager}),
                              coder=FakeCoder([]), run_id="r1", start_reporter=False,
                              hooks=make_hooks(feats, **hooks), overrides=overrides)


def resume(settings, feats, **hooks):  # noqa: F811
    settings.approval_timeout_s = 0
    return runner.resume_run("r1", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                             hooks=make_hooks(feats, **hooks))


# ---- the table ----

@pytest.mark.parametrize("start", [
    Settings(),
    load_settings(REPO_ROOT / "factory.toml"),
    Settings(max_features=5, run_budget_s=77, feature_budget_s=7, approval="required"),
])
def test_standard_changes_nothing(start):
    after = start.model_copy(deep=True)
    apply_size(after, "standard")
    assert after == start and SIZES["standard"] == {}


def test_fix_and_large_set_the_four_settings():
    small, big = Settings(), Settings()
    apply_size(small, "fix")
    apply_size(big, "large")
    assert (small.size, *of_table(small)) == ("fix", 1, 3600, 1800, "off")
    assert (big.size, *of_table(big)) == ("large", 8, 21600, 2400, "required")


def test_an_unknown_size_is_refused():
    s = Settings()
    with pytest.raises(ValueError, match="huge.*fix, standard, large"):
        apply_size(s, "huge")
    assert s == Settings()


def test_no_size_touches_a_safety_setting():
    for size, values in SIZES.items():
        assert set(values) <= FROM_THE_TABLE, size
        before, after = Settings(), Settings()
        apply_size(after, size)
        changed = {k for k, v in after.model_dump().items() if v != before.model_dump()[k]}
        assert changed <= FROM_THE_TABLE | {"size"}, size
    for name in ("destructive_guard", "guard_env", "security_check", "security_block_severity", "standards_check",
                 "supersede_tests", "build_check", "push", "merge", "deploy"):
        assert name in Settings.model_fields and not any(name in values for values in SIZES.values())


# ---- what beats what ----

def test_explicit_flag_beats_size():
    s = Settings()
    runner.apply_overrides(s, {"approval": "off", "size": "large"})  # whatever the order they were given in
    assert (s.size, s.approval, s.max_features) == ("large", "off", 8)
    s = Settings()
    runner.apply_overrides(s, {"size": "fix", "approval": "required"})
    assert (s.size, s.approval, s.max_features) == ("fix", "required", 1)


def test_the_size_beats_factory_toml(tmp_path):
    toml = tmp_path / "factory.toml"
    toml.write_text('max_features = 3\nrun_budget_s = 99\napproval = "required"\n', encoding="utf-8")
    s = load_settings(toml)
    runner.apply_overrides(s, {"size": "fix"})
    assert of_table(s) == (1, 3600, 1800, "off")
    s = load_settings(toml)
    runner.apply_overrides(s, {})
    assert of_table(s) == (3, 99, 2400, "required")


def test_a_size_in_factory_toml_applies_until_the_flag_names_another(tmp_path):
    toml = tmp_path / "factory.toml"
    toml.write_text('size = "large"\nmax_features = 3\n', encoding="utf-8")
    s = load_settings(toml)
    runner.apply_overrides(s, {})
    assert (s.size, *of_table(s)) == ("large", 8, 21600, 2400, "required")
    s = load_settings(toml)
    runner.apply_overrides(s, {"size": "standard"})
    assert (s.size, *of_table(s)) == ("standard", 3, 10800, 2400, "off")


# ---- the run ----

def test_resume_keeps_the_size(mini_repo, settings, problem):  # noqa: F811
    fresh = settings.model_copy()  # what `factory resume r1` loads
    first = ScriptedFeatures({"f1": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        run(problem, mini_repo, sized(settings, "fix"), first, manager=[manager_json(1)], overrides={"size": "fix"})
    assert load_state(settings.runs_root / "r1").size == "fix"
    second = ScriptedFeatures({"f1": [done()]})
    out = resume(fresh, second)
    assert of_table(second.contexts[0].settings) == (1, 3600, 1800, "off")
    assert events_of(out, "budget")[-1]["run_budget_s"] == 3600 and "Size: fix" in report(out)


def test_resume_keeps_the_size_factory_toml_had_at_the_start(mini_repo, settings, problem):  # noqa: F811
    """factory.toml changed in between: a run does not change size halfway."""
    first = ScriptedFeatures({"f1": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        run(problem, mini_repo, settings, first, manager=[manager_json(1)], overrides={})
    later = settings.model_copy(update={"size": "large"})
    second = ScriptedFeatures({"f1": [done()]})
    out = resume(later, second)
    assert out.verdict == "full_green" and second.contexts[0].settings.size == "standard"
    assert second.contexts[0].settings.approval == "off"


def test_the_spec_and_the_report_show_the_size(mini_repo, settings, problem):  # noqa: F811
    person = Person(APPROVE)
    out = run(problem, mini_repo, sized(settings, "large"), ScriptedFeatures({"f1": [done()]}),
              manager=[manager_json(1)], wait_for_decision=person)
    assert out.verdict == "full_green"
    assert "\nSize: large\n" in person.specs[0].split("## Goal")[0]
    saved = next((out.paths.repo / "docs" / "specs").glob("*.spec.md")).read_text(encoding="utf-8")
    assert "\nSize: large\n" in saved.split("## What was asked")[0]
    lines = report(out).splitlines()
    assert lines[lines.index("Size: large") + 1].startswith("Plan: approved by Asha")


def test_the_report_of_a_fix_says_nobody_approved_it(mini_repo, settings, problem):  # noqa: F811
    settings.approval = "required"  # factory.toml asks for approval; a fix goes without, and the report says so
    out = run(problem, mini_repo, sized(settings, "fix"), ScriptedFeatures({"f1": [done()]}),
              manager=[manager_json(1)])
    lines = report(out).splitlines()
    assert out.verdict == "full_green"
    assert lines[lines.index("Size: fix") + 1] == "Plan: not approved by a person (the approval step was off)"


def test_a_fix_that_needs_more_than_one_feature_stops(mini_repo, settings, problem):  # noqa: F811
    feats = ScriptedFeatures({})
    llm = FakeLLM({"manager": [manager_json(3)]})  # one reply: the Manager is not told to merge its features
    out = run(problem, mini_repo, sized(settings, "fix"), feats, manager=None, llm=llm)
    assert out.verdict == "needs_input" and feats.calls == [] and out.features == []
    assert out.final_sha == load_state(out.paths.run_dir).start_sha and out.delivery_branch == ""
    for text in (out.note, report(out)):
        assert "3 features" in text and "f2: Feature 2" in text and "--size standard" in text
    [stop] = events_of(out, "size_stop")
    assert (stop["size"], stop["features"], stop["limit"]) == ("fix", 3, 1)
    assert not [e for e in events_of(out) if e.get("error")]


def test_a_fix_with_one_feature_is_built(mini_repo, settings, problem):  # noqa: F811
    out = run(problem, mini_repo, sized(settings, "fix"), ScriptedFeatures({"f1": [done()]}),
              manager=[manager_json(1)])
    assert out.verdict == "full_green" and out.note == "" and not events_of(out, "size_stop")


def test_standard_still_asks_the_manager_to_merge(mini_repo, settings, problem):  # noqa: F811
    settings.max_features = 1  # a low limit in factory.toml works as before: only `fix` stops
    out = run(problem, mini_repo, sized(settings, "standard"), ScriptedFeatures({"f1": [done()]}),
              manager=[manager_json(3), manager_json(1)])
    assert out.verdict == "full_green" and not events_of(out, "size_stop")


def test_a_replanned_fix_that_grows_stops_too(mini_repo, settings, problem):  # noqa: F811
    person = Person(("change", "Also add coupons"))
    out = run(problem, mini_repo, sized(settings, "fix", approval="required"), ScriptedFeatures({}),
              manager=[manager_json(1), manager_json(2)], wait_for_decision=person)
    assert out.verdict == "needs_input" and "2 features" in out.note and len(person.specs) == 1


def test_a_big_change_request_does_not_grow_a_fix(mini_repo, settings, problem):  # noqa: F811
    def sends(fc, request, feedback):
        submit_change(fc.run_dir, "Add coupons and gift cards.")
        return done()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [sends]})
    out = run(problem, mini_repo, sized(settings, "fix"), feats, manager=[manager_json(1), manager_json(2)])
    assert out.verdict == "full_green" and [c["id"] for c in feats.calls] == ["f1"]  # the fix itself is delivered
    assert list_changes(out.paths.run_dir)[0]["state"] == "failed"
    [event] = events_of(out, "change_request_failed")
    assert "2 features" in event["error"] and "--size standard" in event["error"]


# ---- the command line ----

@pytest.fixture
def factory_run(tmp_path, monkeypatch):
    """`factory run` in a folder with the repo's own factory.toml and a fake pipeline: (start, what it was given)."""
    shutil.copy(REPO_ROOT / "factory.toml", tmp_path / "factory.toml")
    (tmp_path / "p.md").write_text("Fix the total\n", encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    seen = {}

    def fake(problem, source, settings, **kw):  # noqa: F811
        seen.update(settings=settings, overrides=kw["overrides"])
        return SimpleNamespace(verdict="needs_input", delivery_branch="", note=seen.get("note", ""),
                               paths=SimpleNamespace(run_dir=tmp_path / "r1", report=tmp_path / "report.md"))

    monkeypatch.setattr(cli, "run_problem", fake)
    return SimpleNamespace(seen=seen, start=lambda *flags: cli.main(
        ["run", "--problem", str(tmp_path / "p.md"), "--repo", str(tmp_path), *flags]))


def test_the_size_flag(factory_run):
    factory_run.start("--size", "large")
    assert factory_run.seen["overrides"] == {"size": "large"}
    assert of_table(factory_run.seen["settings"]) == (8, 21600, 2400, "required")
    factory_run.start("--size", "large", "--approval", "off", "--no-questions")
    assert factory_run.seen["settings"].approval == "off"
    factory_run.start()
    assert factory_run.seen["overrides"] == {}
    assert of_table(factory_run.seen["settings"]) == (3, 10800, 2400, "off")  # as before there were sizes
    with pytest.raises(SystemExit):
        factory_run.start("--size", "huge")


def test_large_with_no_questions_is_an_error(factory_run, capsys):
    assert factory_run.start("--size", "large", "--no-questions") == 2
    err = capsys.readouterr().err
    assert factory_run.seen == {} and "--size large" in err and "--approval off" in err
    assert factory_run.start("--size", "fix", "--no-questions") == 1  # it did start


def test_a_fix_that_stopped_says_why_on_the_command_line(factory_run, capsys):
    factory_run.seen["note"] = "This work needs 3 features; start it again with --size standard."
    assert factory_run.start("--size", "fix") == 1
    err = capsys.readouterr().err
    assert "--size standard" in err and "database" not in err


def test_evals_are_always_standard(tmp_path, mini_repo, monkeypatch):
    from factory import evals
    seen = {}

    def fake(problem, repo, settings, **kw):  # noqa: F811
        seen["settings"] = settings
        raise RuntimeError("stop here")

    monkeypatch.setattr(evals, "run_problem", fake)
    evals.run_evals(Settings(runs_root=tmp_path / "runs", target_repo=mini_repo, size="fix"), ["01-pluck"])
    assert seen["settings"].size == "standard" and seen["settings"].max_features == Settings().max_features
