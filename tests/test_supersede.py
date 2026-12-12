"""Change requests that modify tested behaviour: classification, test retirement, replacement tests, resume."""

import json
import subprocess

from factory import runner, supersede
from factory.changes import submit_change
from factory.stacks import BUILTIN
from factory.state import load_state
from factory.supersede import _remove_braced, _remove_js, _remove_python, retire_tests
from factory.workspace import commit_all, head
from tests.fakes import FakeCoder, FakeLLM
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures, _outcome, baseline, done, events_of, feature_of, make_hooks, manager_json, problem, settings,
)

PY = BUILTIN["python-pytest"]
DISCOUNT_TESTS = (
    "from calc import add\n\n\n"
    "def test_discount_is_ten_percent():\n    assert add(90, 10) == 100\n\n\n"
    "def test_add_zero():\n    assert add(0, 0) == 0\n"
)
OLD_ID = "tests.test_factory_discount::test_discount_is_ten_percent"


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def impact_json(kind="modifies", tests=(OLD_ID,), criteria=("discount is 10%",), feature="f2",
                evidence="The discount is now 15%") -> str:
    return json.dumps({"kind": kind, "reason": "the discount is now 15%", "superseded_criteria": list(criteria),
                       "superseded_tests": list(tests), "replacement_feature": feature if kind == "modifies" else "",
                       "evidence": evidence if kind == "modifies" else ""})


def change_json(title="Discount 15%") -> str:
    return json.dumps({"summary": "Change the discount", "features": [
        {"id": "f1", "title": title, "description": "the discount becomes 15%",
         "acceptance_criteria": ["discount is 15%"]}], "questions": [], "assumptions": []})


def writes_discount_tests(change: str | None = "The discount is now 15%, not 10%."):
    """f1 is done with a factory test file; it submits a change request while it runs."""
    def behave(fc, request, feedback):
        if change:
            submit_change(fc.run_dir, change)
        start = head(fc.repo)
        (fc.repo / "tests" / "test_factory_discount.py").write_text(DISCOUNT_TESTS, encoding="utf-8", newline="\n")
        fc.log.log("orchestrator", "tests_written", feature=feature_of(request), attempt=1, collected=True,
                   files=["tests/test_factory_discount.py"], holdout=[])
        end = commit_all(fc.repo, "factory: f1/1 done: discount")
        return _outcome(feature_of(request), "done", start, end)
    return behave


def run(problem, source, settings, feats, replies, initial=False, base=None):
    settings.supersede_initial = initial
    llm = FakeLLM(replies)
    out = runner.run_problem(problem, str(source), settings, llm=llm, coder=FakeCoder([]), run_id="r1",
                             start_reporter=False, hooks=make_hooks(feats, base=base, assess_change=supersede.assess))
    return out, llm


# ---- removing one declaration ----

def test_remove_python_function_with_decorators_and_in_a_class():
    text = ("import pytest\n\n\n@pytest.mark.slow\ndef test_a():\n    assert 1\n\n\ndef test_b():\n    assert 2\n\n\n"
            "class TestC:\n    def test_only(self):\n        assert 3\n")
    out = _remove_python(text, [], "test_a")
    assert "test_a" not in out and "@pytest.mark.slow" not in out and "def test_b" in out
    out = _remove_python(text, ["TestC"], "test_only")
    assert "test_only" not in out and "class TestC:\n    pass\n" in out
    assert _remove_python(text, [], "test_missing") is None


def test_remove_js_call_by_title_suffix():
    text = ("describe('Cart', () => {\n  it('adds an item', () => {\n    expect(add({ a: 1 })).toBe(1);\n  });\n\n"
            "  test(\"keeps } in strings\", () => {\n    expect('}').toBe('}');\n  });\n});\n")
    out = _remove_js(text, "Cart adds an item")
    assert out == ("describe('Cart', () => {\n\n  test(\"keeps } in strings\", () => {\n    expect('}').toBe('}');\n"
                   "  });\n});\n")
    assert _remove_js(text, "Cart nothing like it") is None


def test_remove_braced_java_method_with_annotation():
    text = ("class FooTest {\n    @Test\n    void addsItem() {\n        assertEquals(1, cart.size());\n    }\n\n"
            "    @Test\n    void keepsIt() {\n        assertTrue(true);\n    }\n}\n")
    out = _remove_braced(text, "addsItem")
    assert "addsItem" not in out and out.count("@Test") == 1 and "keepsIt" in out


# ---- retire_tests on a real repo ----

def _known(repo):
    return {"tests.test_calc::test_add", "tests.test_calc::test_add_negative"}


def test_retire_one_test_edits_the_file_and_all_tests_removes_it(mini_repo):
    out = retire_tests(mini_repo, PY, ["tests.test_calc::test_add_negative"], _known(mini_repo))
    assert out.retired == ["tests.test_calc::test_add_negative"] and out.files_edited == ["tests/test_calc.py"]
    text = (mini_repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert "test_add_negative" not in text and "def test_add():" in text
    git(mini_repo, "checkout", "--", ".")
    out = retire_tests(mini_repo, PY, sorted(_known(mini_repo)), _known(mini_repo))
    assert out.files_removed == ["tests/test_calc.py"] and not (mini_repo / "tests" / "test_calc.py").exists()


def test_retire_skips_a_partly_named_parametrised_test_and_unknown_files(mini_repo):
    (mini_repo / "tests" / "test_calc.py").write_text(
        "import pytest\n\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_p(n):\n    assert n\n\n\n"
        "def test_add():\n    assert True\n", encoding="utf-8")
    known = {"tests.test_calc::test_p[1]", "tests.test_calc::test_p[2]", "tests.test_calc::test_add"}
    out = retire_tests(mini_repo, PY, ["tests.test_calc::test_p[1]", "nowhere.test_x::test_y"], known)
    assert out.retired == [] and set(out.skipped) == {"tests.test_calc::test_p[1]", "nowhere.test_x::test_y"}
    out = retire_tests(mini_repo, PY, ["tests.test_calc::test_p[1]", "tests.test_calc::test_p[2]"], known)
    assert sorted(out.retired) == ["tests.test_calc::test_p[1]", "tests.test_calc::test_p[2]"]


def _node_test_repo(tmp_path):
    """Two node --test files: every JUnit id is "test::<title>", which names no file."""
    repo = tmp_path / "node-repo"
    (repo / "client" / "test").mkdir(parents=True)
    (repo / "client" / "test" / "factory_sidebar.test.js").write_text(
        'import { test } from "node:test";\n\n'
        'test("AC1: order is Dashboard, Profile", () => {});\n\n'
        'test("AC2: each item has a path", () => {});\n', encoding="utf-8")
    (repo / "client" / "test" / "pomodoro.test.js").write_text(
        'import { test } from "node:test";\n\ntest("starts at 25 minutes", () => {});\n', encoding="utf-8")
    git(repo.parent, "init", "-q", str(repo))
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=f@x", "-c", "user.name=f", "commit", "-qm", "init")
    return repo


NODE_KNOWN = {"test::AC1: order is Dashboard, Profile", "test::AC2: each item has a path", "test::starts at 25 minutes"}


def test_retire_finds_the_file_of_a_node_test_id_by_its_declaration(tmp_path):
    # run 20261211-214126: "test::AC1: ..." fitted every *.test.js file -> "more than one file could hold it"
    repo = _node_test_repo(tmp_path)
    node = BUILTIN["node-jest"]
    out = retire_tests(repo, node, ["test::AC1: order is Dashboard, Profile"], NODE_KNOWN)
    assert out.retired == ["test::AC1: order is Dashboard, Profile"] and not out.skipped
    assert out.files_edited == ["client/test/factory_sidebar.test.js"]
    text = (repo / "client" / "test" / "factory_sidebar.test.js").read_text(encoding="utf-8")
    assert "AC1" not in text and "AC2: each item has a path" in text
    assert "starts at 25 minutes" in (repo / "client" / "test" / "pomodoro.test.js").read_text(encoding="utf-8")


def test_retire_removes_a_node_file_when_all_its_tests_are_named(tmp_path):
    repo = _node_test_repo(tmp_path)
    named = ["test::AC1: order is Dashboard, Profile", "test::AC2: each item has a path"]
    out = retire_tests(repo, BUILTIN["node-jest"], named, NODE_KNOWN)
    assert out.files_removed == ["client/test/factory_sidebar.test.js"] and sorted(out.retired) == named
    assert (repo / "client" / "test" / "pomodoro.test.js").exists()


def test_retire_still_skips_a_title_declared_in_two_files(tmp_path):
    repo = _node_test_repo(tmp_path)
    (repo / "client" / "test" / "pomodoro.test.js").write_text(
        'import { test } from "node:test";\n\ntest("AC1: order is Dashboard, Profile", () => {});\n',
        encoding="utf-8")
    out = retire_tests(repo, BUILTIN["node-jest"], ["test::AC1: order is Dashboard, Profile"], NODE_KNOWN)
    assert out.retired == [] and out.skipped == {"test::AC1: order is Dashboard, Profile":
                                                 "more than one file could hold it"}


# ---- in a run ----

def test_modifying_change_retires_the_old_test_in_a_commit_and_plans_replacements(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, llm = run(problem, mini_repo, settings, feats,
                   {"manager": [manager_json(1), change_json()], "change_impact": [impact_json()]})

    assert out.verdict == "full_green"
    repo = out.paths.repo
    text = (repo / "tests" / "test_factory_discount.py").read_text(encoding="utf-8")
    assert "test_discount_is_ten_percent" not in text and "test_add_zero" in text
    log = git(repo, "log", "--format=%s%n%b")
    assert "factory: retire 1 superseded test(s) for cr-" in log and f"- {OLD_ID}" in log
    event = events_of(out, "tests_superseded")[0]
    assert event["tests"] == [OLD_ID] and event["files_edited"] == ["tests/test_factory_discount.py"]
    # the classifier saw the change, the built feature's criteria and the test ids grouped by feature
    prompt = dict(llm.prompts)["change_impact"]
    assert "15%, not 10%" in prompt and "thing 1 works" in prompt and f"tests written for f1:\n- tests.test_factory_discount::test_add_zero\n- {OLD_ID}" in prompt
    # the replacement feature is told to write tests for the new behaviour; the retirement precedes its baseline
    request = feats.calls[1]["request"]
    assert "## Replaces earlier behaviour" in request and "discount is 10%" in request and OLD_ID in request
    assert "Replacement tests check the new behaviour" in request
    state = load_state(out.paths.run_dir)
    assert state.superseded[0]["tests"] == [OLD_ID] and state.superseded[0]["feature"] == "f2"
    retire_sha = event["sha"]
    assert git(repo, "merge-base", "--is-ancestor", retire_sha, "HEAD") == ""
    assert feats.contexts[1].repo == repo
    report = out.paths.report.read_text(encoding="utf-8")
    assert "## Superseded tests" in report and "retired 1 test(s)" in report
    marker = json.loads(next((out.paths.run_dir / "changes").glob("*.impact.json")).read_text(encoding="utf-8"))
    assert marker["retired"] == [OLD_ID] and marker["sha"] == retire_sha


def test_a_modifies_answer_without_a_real_quote_retires_nothing(mini_repo, settings, problem):
    """The model says "modifies" but quotes words that are not in the change: treated as additive."""
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1), change_json()],
        "change_impact": [impact_json(evidence="The discount must be removed entirely")]})
    assert out.verdict == "full_green"
    assert not events_of(out, "tests_superseded")
    assert "test_discount_is_ten_percent" in (out.paths.repo / "tests" / "test_factory_discount.py").read_text()
    assert "Replaces earlier behaviour" not in feats.calls[1]["request"]
    event = events_of(out, "change_impact")[0]
    assert event["impact"] == "additive" and event["downgraded_evidence"] == "The discount must be removed entirely"


def test_a_modifies_answer_quoting_two_parts_of_the_change_is_kept(mini_repo, settings, problem):
    """A "modifies" whose evidence joins two sentences of the change with ";" retires the tests it names."""
    change = "The discount is now 15%. Please drop the 10% rule."
    feats = ScriptedFeatures({"f1": [writes_discount_tests(change)], "f2": [done()]})
    evidence = "The discount is now 15%; drop the 10% rule"
    out, _ = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1), change_json()],
        "change_impact": [impact_json(evidence=evidence)]})
    event = events_of(out, "change_impact")[0]
    assert event["impact"] == "modifies" and "downgraded_evidence" not in event
    assert events_of(out, "tests_superseded")


def test_quote_matching_ignores_case_spacing_quotes_and_end_punctuation():
    text = "Rules:\n- The discount is now  15%,\n  not 10%.\n"
    assert supersede.quoted_in('"the discount is now 15%, not 10%."', text)
    assert supersede.quoted_in("`The discount` is now 15%", text)
    assert not supersede.quoted_in("The discount is now 20%", text)
    assert not supersede.quoted_in("15%", text)  # too short to be evidence
    assert not supersede.quoted_in("", text)


def test_quote_may_join_parts_of_the_change():
    """Kalamio, 11 Dec: the model joined two bullets with "; " and a correct "modifies" was downgraded."""
    text = ("Change the shared helper so that:\n\n"
            '- items from 1 to 4 weeks ago show weeks, for example "2w ago";\n'
            '- items from an earlier calendar year show the year, for example "8 Mar 2025".\n')
    joined = ('items from 1 to 4 weeks ago show weeks, for example "2w ago"; '
              'items from an earlier calendar year show the year, for example "8 Mar 2025"')
    assert supersede.quoted_in(joined, text)
    assert supersede.quoted_in('"items from 1 to 4 weeks ago show weeks ... show the year, for example "8 Mar 2025"', text)
    assert supersede.quoted_in("items from 1 to 4 weeks ago show weeks… for example \"8 Mar 2025\"", text)
    # every part must be in the change: one invented part fails the whole quote
    assert not supersede.quoted_in('items from 1 to 4 weeks ago show weeks; items older than a year are hidden', text)
    assert not supersede.quoted_in("weeks; year", text)  # the parts together are too short to be evidence
    assert not supersede.quoted_in(" ; ... ", text)


def test_the_problem_statement_retires_at_most_the_initial_cap(mini_repo, settings, problem):
    settings.supersede_initial_max_tests = 1
    feats = ScriptedFeatures({"f1": [done()]})
    both = baseline(passed=("tests.test_calc::test_add", "tests.test_calc::test_add_negative"))
    out, _ = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1)],
        "change_impact": [impact_json(tests=["tests.test_calc::test_add_negative", "tests.test_calc::test_add"],
                                      criteria=(), feature="f1", evidence="a cart and checkout")]},
        initial=True, base=both)
    assert out.verdict == "full_green"
    assert events_of(out, "tests_supersede_capped")[0]["not_retired"] == ["tests.test_calc::test_add"]
    assert events_of(out, "tests_superseded")[0]["tests"] == ["tests.test_calc::test_add_negative"]


def test_additive_change_retires_nothing(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [writes_discount_tests("Add a coupon list.")], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats,
                 {"manager": [manager_json(1), change_json("Coupons")], "change_impact": [impact_json("additive")]})
    assert not events_of(out, "tests_superseded")
    assert "test_discount_is_ten_percent" in (out.paths.repo / "tests" / "test_factory_discount.py").read_text()
    assert "Replaces earlier behaviour" not in feats.calls[1]["request"]
    assert events_of(out, "change_impact")[0]["impact"] == "additive"


def test_only_named_known_tests_are_retired_and_the_cap_holds(mini_repo, settings, problem):
    settings.supersede_max_tests = 1
    named = ["tests.test_factory_discount::test_add_zero", OLD_ID, "tests.test_made_up::test_x"]
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats,
                 {"manager": [manager_json(1), change_json()], "change_impact": [impact_json(tests=named)]})
    assert events_of(out, "change_impact")[0]["ignored"] == ["tests.test_made_up::test_x"]
    assert events_of(out, "tests_supersede_capped")[0]["not_retired"] == [OLD_ID]
    assert events_of(out, "tests_superseded")[0]["tests"] == ["tests.test_factory_discount::test_add_zero"]
    assert "test_discount_is_ten_percent" in (out.paths.repo / "tests" / "test_factory_discount.py").read_text()


def test_retirement_that_breaks_the_suite_is_undone(mini_repo, settings, problem):
    def behave(fc, request, feedback):
        submit_change(fc.run_dir, "Drop the helper tests.")
        start = head(fc.repo)
        (fc.repo / "tests" / "test_factory_helper.py").write_text("HELPER = 1\n\n\ndef test_helper():\n    assert HELPER\n",
                                                                 encoding="utf-8")
        (fc.repo / "tests" / "test_factory_user.py").write_text(
            "from tests.test_factory_helper import HELPER\n\n\ndef test_user():\n    assert HELPER\n", encoding="utf-8")
        (fc.repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
        return _outcome(feature_of(request), "done", start, commit_all(fc.repo, "factory: f1 done"))

    feats = ScriptedFeatures({"f1": [behave], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1), change_json()],
        "change_impact": [impact_json(tests=["tests.test_factory_helper::test_helper"],
                                      evidence="Drop the helper tests.")]})
    assert not events_of(out, "tests_superseded")
    failed = events_of(out, "tests_supersede_failed")[-1]
    assert "crashed" in failed["reason"] or "disappeared" in failed["reason"]
    assert (out.paths.repo / "tests" / "test_factory_helper.py").exists()
    assert "retire" not in git(out.paths.repo, "log", "--format=%s")


def test_classifier_failure_is_logged_and_the_change_goes_on(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats,
                 {"manager": [manager_json(1), change_json()], "change_impact": ["no", "no", "no"]})
    assert out.verdict == "full_green" and [c["id"] for c in feats.calls] == ["f1", "f2"]
    assert events_of(out, "change_impact_failed")
    assert "classification failed" in out.paths.report.read_text(encoding="utf-8")


def test_switched_off_makes_no_call(mini_repo, settings, problem):
    settings.supersede_tests = False
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, llm = run(problem, mini_repo, settings, feats, {"manager": [manager_json(1), change_json()]})
    assert out.verdict == "full_green" and all(agent != "change_impact" for _, agent in llm.calls)


def test_resume_reuses_the_decision_and_never_retires_twice(mini_repo, settings, problem, tmp_path):
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats,
                 {"manager": [manager_json(1), change_json()], "change_impact": [impact_json()]})
    run_dir = out.paths.run_dir
    marker = next((run_dir / "changes").glob("*.impact.json"))
    plan_file = marker.with_name(marker.name.replace(".impact.json", ".plan.json"))
    plan_file.unlink()  # as if the run stopped after the retirement, before the plan was saved
    state = load_state(run_dir)
    state.features = state.features[:1]
    from factory.state import save_state
    save_state(run_dir, state)

    second = ScriptedFeatures({"f2": [done()]})
    out2 = runner.resume_run("r1", settings, llm=FakeLLM({"manager": [change_json()]}), coder=FakeCoder([]),
                             start_reporter=False, hooks=make_hooks(second, assess_change=supersede.assess))
    assert out2.verdict == "full_green"
    assert "## Replaces earlier behaviour" in second.calls[0]["request"]
    assert len(load_state(run_dir).superseded) == 1 and len(events_of(out2, "tests_superseded")) == 1


def test_problem_statement_that_changes_repo_tests_retires_them_before_f1(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    both = baseline(passed=("tests.test_calc::test_add", "tests.test_calc::test_add_negative"))
    out, llm = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1)],
        "change_impact": [impact_json(tests=["tests.test_calc::test_add_negative"], criteria=(), feature="f1",
                                       evidence="a cart and checkout")]},
        initial=True, base=both)
    assert out.verdict == "full_green"
    assert "the repository's own tests:\n- tests.test_calc::test_add" in dict(llm.prompts)["change_impact"]
    assert "test_add_negative" not in (out.paths.repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert "## Replaces earlier behaviour" in feats.calls[0]["request"]
    assert "Replaces earlier behaviour" in (out.paths.run_dir / "features.json").read_text(encoding="utf-8")
    state = load_state(out.paths.run_dir)
    assert state.superseded[0]["name"] == "problem" and (out.paths.run_dir / "impact.json").exists()


def test_the_in_loop_check_sees_a_node_tests_code_and_the_run_requests(tmp_path):
    from factory.supersede import _declaration, request_texts
    text = ('import { test } from "node:test";\n\n'
            'test("AC1: order", () => {\n  assert.ok(true);\n});\n\n'
            'test("AC2: each navItem has correct navigation path", () => {\n'
            '  assert.deepEqual(items, [{ label: "Profile" }, { label: "Tasks" }]);\n});\n')
    code = _declaration("client/test/s.test.js", text, "test::AC2: each navItem has correct navigation path")
    assert code.startswith('test("AC2: each navItem') and code.endswith("});")
    assert 'label: "Profile"' in code and "AC1" not in code
    run_dir = tmp_path / "run"
    (run_dir / "changes").mkdir(parents=True)
    (run_dir / "problem.md").write_text("Swap the links.", encoding="utf-8")
    (run_dir / "changes" / "cr-001.md").write_text("Also rename Tasks.", encoding="utf-8")
    assert request_texts(run_dir) == "Swap the links.\n\nAlso rename Tasks."


# ---- the problem checked against the code: already_satisfied / stale_premise ----

SUM_LINE = "def add(a, b): return a + b"


def premise_json(kind, snippet=SUM_LINE, path="calc.py", quote="calc.py subtracts its arguments") -> str:
    return json.dumps({"kind": kind, "reason": "the code already adds", "superseded_criteria": [],
                       "superseded_tests": [], "replacement_feature": "", "evidence": "",
                       "problem_quote": quote, "repo_evidence": [{"path": path, "snippet": snippet}]})


def stale_problem(problem):
    problem.write_text("calc.py subtracts its arguments. Make add in calc.py add them.\n", encoding="utf-8")
    return problem


def test_a_stale_premise_with_ask_questions_off_stops_before_any_feature(mini_repo, settings, problem):
    """Run 20261212-005002: the problem described an order the code no longer had; 80 minutes went into it."""
    settings.ask_questions = False
    feats = ScriptedFeatures({"f1": [done()]})
    out, llm = run(stale_problem(problem), mini_repo, settings, feats,
                   {"manager": [manager_json(1)], "change_impact": [premise_json("stale_premise")]}, initial=True)
    assert out.verdict == "needs_input"
    assert feats.calls == []
    assert "--- calc.py\n" + SUM_LINE in dict(llm.prompts)["change_impact"]  # the model saw the named source
    assert events_of(out, "premise_mismatch")[0]["quote"] == "calc.py subtracts its arguments"
    assert events_of(out, "premise_stop")


def test_an_answered_stale_premise_goes_on_with_the_correction_in_every_request(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})

    def wait(run_dir, questions, timeout_s, log):
        from factory.questions import AnswerSet
        return AnswerSet({"premise": "build from the code as it is"}, ["premise"], [])

    settings.supersede_initial = True
    llm = FakeLLM({"manager": [manager_json(1)], "change_impact": [premise_json("stale_premise")]})
    out = runner.run_problem(stale_problem(problem), str(mini_repo), settings, llm=llm, coder=FakeCoder([]),
                             run_id="r1", start_reporter=False,
                             hooks=make_hooks(feats, wait=wait, post=lambda *a, **k: None,
                                              assess_change=supersede.assess))
    assert out.verdict == "full_green"
    assert "Answer: build from the code as it is" in feats.calls[0]["request"]
    assert "calc.py: " + SUM_LINE in feats.calls[0]["request"]


def test_a_premise_answer_without_real_source_text_is_downgraded_to_additive(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    out, _ = run(stale_problem(problem), mini_repo, settings, feats,
                 {"manager": [manager_json(1)],
                  "change_impact": [premise_json("stale_premise", snippet="def add(a, b): return a - b")]},
                 initial=True)
    assert out.verdict == "full_green" and len(feats.calls) == 1
    event = events_of(out, "change_impact")[0]
    assert event["impact"] == "additive" and "no quoted source text" in event["premise_downgraded"]


def test_a_stale_premise_whose_quote_is_not_in_the_problem_is_downgraded(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    out, _ = run(stale_problem(problem), mini_repo, settings, feats,
                 {"manager": [manager_json(1)], "change_impact": [premise_json("stale_premise", quote="it divides")]},
                 initial=True)
    assert out.verdict == "full_green"
    assert "quote was not found" in events_of(out, "change_impact")[0]["premise_downgraded"]


def test_evidence_must_name_a_tracked_file_inside_the_repo(mini_repo):
    ev = supersede.RepoEvidence
    assert supersede.evidence_found(mini_repo, [ev(path="./calc.py", snippet="def  add(a, b):\n return a + b")])
    assert not supersede.evidence_found(mini_repo, [ev(path="../calc.py", snippet=SUM_LINE)])
    assert not supersede.evidence_found(mini_repo, [ev(path=str(mini_repo / "calc.py"), snippet=SUM_LINE)])
    assert not supersede.evidence_found(mini_repo, [ev(path="calc.py", snippet="return")])  # too short
    assert not supersede.evidence_found(mini_repo, [ev(path="missing.py", snippet=SUM_LINE)])


def test_already_satisfied_reaches_the_features_as_a_claim(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    problem.write_text("Make add in calc.py add its arguments.\n", encoding="utf-8")
    out, _ = run(problem, mini_repo, settings, feats,
                 {"manager": [manager_json(1)], "change_impact": [premise_json("already_satisfied", quote="")]},
                 initial=True)
    assert out.verdict == "full_green"
    assert "the code already adds" in feats.contexts[0].satisfied_claim and SUM_LINE in feats.contexts[0].satisfied_claim


def test_a_change_request_never_gets_a_premise_answer(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [writes_discount_tests()], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, {
        "manager": [manager_json(1), change_json()], "change_impact": [premise_json("already_satisfied")]})
    event = events_of(out, "change_impact")[0]
    assert event["impact"] == "additive" and "only the problem statement" in event["premise_downgraded"]


def test_relevant_sources_finds_react_components_named_in_plain_words(tmp_path):
    repo = tmp_path / "web"
    for rel in ("client/src/components/Layout/Sidebar.jsx", "client/src/components/FocusTimer.jsx",
                "client/src/App.jsx", "client/src/pages/Dashboard.jsx", "client/test/sidebar.test.js"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("export default 1;\n", encoding="utf-8")
    git(repo.parent, "init", "-q", str(repo))
    git(repo, "add", "-A")
    found = supersede.relevant_sources(repo, "Swap the links in the left sidebar; keep the Focus Timer third.",
                                       BUILTIN["node-vitest"])
    assert found == ["client/src/components/FocusTimer.jsx", "client/src/components/Layout/Sidebar.jsx"]
