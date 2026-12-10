import pytest

from factory import state as state_mod
from factory.errors import FactoryError
from factory.stacks import BUILTIN
from factory.state import FeatureState, RunState, load_state, save_state


def make_state(**kw) -> RunState:
    base = dict(run_id="r1", problem_path="p.md", repo_source="/x/repo", pristine="/x/repo", url=None, ref=None)
    base.update(kw)
    return RunState(**base)


def test_round_trip(tmp_path):
    st = make_state(
        profile=BUILTIN["python-pytest"],
        start_sha="a" * 40,
        last_green_sha="b" * 40,
        delivery_branch="factory/r1",
        url="https://example.com/acme/shop.git",
        ref="main",
        features=[
            FeatureState(id="f1", title="Add cart", status="done", attempts=1, start_sha="a", end_sha="b",
                         new_passed=3, new_total=3, holdout_passed=1, holdout_total=1, reviewer_approved=True,
                         summary="ok"),
            FeatureState(id="f2", title="Checkout"),
        ],
        verdict="partial",
    )
    save_state(tmp_path, st)
    assert (tmp_path / "state.json").is_file()
    assert load_state(tmp_path) == st


def test_defaults():
    st = make_state()
    assert st.profile is None and st.features == [] and st.verdict is None
    assert st.start_sha == "" and st.last_green_sha == "" and st.delivery_branch == ""
    assert st.pr_number is None and st.pr_url == ""
    f = FeatureState(id="f1", title="t")
    assert f.status == "pending" and f.attempts == 0 and f.reviewer_approved is None and f.summary == ""


def test_invalid_status_rejected():
    with pytest.raises(ValueError):
        FeatureState(id="f1", title="t", status="finished")


def test_save_uses_write_atomic_and_leaves_no_tmp(tmp_path, monkeypatch):
    calls = []
    real = state_mod.write_atomic

    def spy(path, text):
        calls.append(path)
        real(path, text)

    monkeypatch.setattr(state_mod, "write_atomic", spy)
    save_state(tmp_path, make_state())
    save_state(tmp_path, make_state(verdict="full_green"))
    assert calls == [tmp_path / "state.json"] * 2
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
    assert load_state(tmp_path).verdict == "full_green"


def test_load_missing_or_corrupt_raises_factory_error(tmp_path):
    with pytest.raises(FactoryError, match="state.json"):
        load_state(tmp_path)
    (tmp_path / "state.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(FactoryError, match="state.json"):
        load_state(tmp_path)


def test_state_file_is_utf8_lf(tmp_path):
    save_state(tmp_path, make_state(features=[FeatureState(id="f1", title="Café")]))
    raw = (tmp_path / "state.json").read_bytes()
    assert b"\r\n" not in raw
    assert "Café" in raw.decode("utf-8")


def test_overrides_round_trip_and_default_empty(tmp_path):
    from factory.state import RunState, load_state, save_state

    old = RunState(run_id="r", problem_path="p", repo_source="s", pristine="x", url=None, ref=None)
    assert old.overrides == {}
    old.overrides = {"push": True, "test_cmd": ["npm", "test"]}
    save_state(tmp_path, old)
    assert load_state(tmp_path).overrides == {"push": True, "test_cmd": ["npm", "test"]}


def test_a_state_file_from_before_the_pr_fields_still_loads(tmp_path):
    old = make_state().model_dump()
    del old["pr_number"], old["pr_url"]
    (tmp_path / "state.json").write_text(__import__("json").dumps(old), encoding="utf-8")
    st = load_state(tmp_path)
    assert st.pr_number is None and st.pr_url == ""
    st.pr_number, st.pr_url = 7, "https://github.com/a/b/pull/7"
    save_state(tmp_path, st)
    assert load_state(tmp_path).pr_number == 7
