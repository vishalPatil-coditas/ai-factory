"""`factory approve` and the `--approval` flag of `factory run`."""

import json
from types import SimpleNamespace

import pytest

from factory import approval, cli
from factory.events import RunLog
from factory.schemas import ManagerPlan
from factory.spec import render_spec


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "factory.toml").write_text(f'runs_root = "{(tmp_path / "runs").as_posix()}"\n', encoding="utf-8")
    (tmp_path / "p.md").write_text("Add a cart\n", encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    return tmp_path


@pytest.fixture
def started(root, monkeypatch):
    """Runs `factory run` with a fake pipeline; returns what it was given."""
    seen = {}

    def fake(problem, source, settings, **kw):
        seen.update(approval=settings.approval, ask=settings.ask_questions, overrides=kw["overrides"])
        return SimpleNamespace(verdict="needs_input", delivery_branch="",
                               paths=SimpleNamespace(run_dir=root / "runs" / "r1", report=root / "report.md"))

    monkeypatch.setattr(cli, "run_problem", fake)
    return seen


def start(root, *flags) -> int:
    return cli.main(["run", "--problem", str(root / "p.md"), "--repo", str(root), *flags])


@pytest.mark.parametrize("flags, expected, overrides", [
    ([], "off", {}),
    (["--approval"], "required", {"approval": "required"}),
    (["--approval", "off"], "off", {"approval": "off"}),
])
def test_run_flag_sets_the_approval_step(root, started, flags, expected, overrides):
    start(root, *flags)
    assert started == {"approval": expected, "ask": True, "overrides": overrides}


def test_required_approval_with_no_questions_is_an_error(root, started, capsys):
    assert start(root, "--approval", "--no-questions") == 2
    assert started == {} and "--approval" in capsys.readouterr().err


def test_required_in_the_settings_file_also_refuses_no_questions(root, started, capsys):
    with (root / "factory.toml").open("a", encoding="utf-8") as f:
        f.write('approval = "required"\n')
    assert start(root, "--no-questions") == 2
    assert start(root, "--no-questions", "--approval", "off") == 1  # needs_input from the fake: it did start


def test_a_run_that_waits_for_approval_says_what_to_do(root, started, capsys):
    run_dir = plan_waiting(root)
    start(root, "--approval")
    err = capsys.readouterr().err
    assert "factory approve r1" in err and "factory resume r1" in err and str(run_dir / "spec.md") in err


def plan_waiting(root, summary="Add a cart"):
    run_dir = root / "runs" / "r1"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "state.json").write_text("{}", encoding="utf-8")
    plan = ManagerPlan.model_validate({"summary": summary, "questions": [], "assumptions": [], "features": [
        {"id": "f1", "title": "Cart", "description": "A cart", "acceptance_criteria": ["items are kept"]}]})
    approval.post_request(run_dir, render_spec("r1", plan, {}, {}, ""), 1, RunLog(run_dir / "events.jsonl"))
    return run_dir


def decision(run_dir):
    return json.loads((run_dir / "approval-decision.json").read_text(encoding="utf-8"))


def test_approve_saves_the_decision_for_the_open_plan(root, capsys):
    run_dir = plan_waiting(root)
    assert cli.main(["approve", "r1", "--by", "Asha"]) == 0
    saved = decision(run_dir)
    assert (saved["action"], saved["by"]) == ("approve", "Asha")
    assert saved["digest"] == approval.read_request(run_dir)["digest"]
    assert "approved" in capsys.readouterr().out


def test_change_sends_the_note(root):
    run_dir = plan_waiting(root)
    (root / "note.md").write_text("Leave checkout out.\n", encoding="utf-8")
    assert cli.main(["approve", "r1", "--change", str(root / "note.md")]) == 0
    assert (decision(run_dir)["action"], decision(run_dir)["note"]) == ("change", "Leave checkout out.")


def test_nothing_to_approve(root, capsys):
    assert cli.main(["approve", "nope"]) == 1
    run_dir = plan_waiting(root)
    approval.close_request(run_dir, "approve")
    assert cli.main(["approve", "r1"]) == 1
    assert "no plan is waiting" in capsys.readouterr().err
    assert cli.main(["approve", "r1", "--change", str(root / "missing.md")]) == 1


def test_evals_never_wait_for_a_person(tmp_path, mini_repo, monkeypatch):
    from factory import evals
    from factory.config import Settings
    seen = {}

    def fake(problem, repo, settings, **kw):
        seen["approval"] = settings.approval
        raise RuntimeError("stop here")

    monkeypatch.setattr(evals, "run_problem", fake)
    evals.run_evals(Settings(runs_root=tmp_path / "runs", target_repo=mini_repo, approval="required"), ["01-pluck"])
    assert seen == {"approval": "off"}
