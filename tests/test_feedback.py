from factory.feedback import (
    Finding,
    RepeatCounter,
    error_excerpt,
    findings_of_tests,
    render,
)
from factory.verifier import TestResult


def test_error_excerpt_keeps_the_error_before_a_long_stack_trace():
    frames = "\n".join(f"    at step{i} (file:///x/node_modules/vite/dist/node.js:{i}:1)" for i in range(100))
    text = ("building...\n" + "progress line\n" * 200 + "error during build:\n"
            "[vite]: Rolldown failed to resolve import \"recharts\"\n" + frames + "\n" + "tail line\n" * 80 + "}")
    out = error_excerpt(text, 1500)
    assert "failed to resolve import \"recharts\"" in out and out.endswith("}") and "    at step" not in out
    assert len(out) <= 1500
    python = 'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\nValueError: bad'
    assert error_excerpt(python, 1500) == "Traceback (most recent call last):\nValueError: bad"
    assert error_excerpt("x" * 50, 10) == "x" * 10


def test_render_gives_each_finding_a_heading_and_budgets_the_whole_message():
    text = render([Finding("build", "the build fails", where=["npm run build"], rule="it must build",
                           evidence="error: boom"),
                   Finding("tests", "2 of the 3 target test(s) fail", where=[f"t{i}" for i in range(30)])])
    assert text.startswith("## Build: the build fails\nChecked: it must build\n- npm run build\nOutput:\n```\nerror: boom")
    assert "## Tests: 2 of the 3 target test(s) fail" in text and "- ... and 15 more" in text
    huge = render([Finding("lint", "the lint check fails", evidence="error\n" + "x" * 50000)])
    assert len(huge) <= 6000
    assert render([]) == ""


def test_the_repeat_counter_ignores_numbers_and_resets_on_a_new_problem():
    counter = RepeatCounter()
    build = Finding("build", "the build fails", evidence="error at line 12")
    assert counter.note([build]) == 1
    assert counter.note([Finding("build", "the build fails", evidence="error at line 40")]) == 2
    assert counter.note([Finding("lint", "the lint check fails")]) == 1
    assert "loop 2 in a row" in render([build], repeat=2)


def test_test_findings_list_each_failing_test_with_its_own_error():
    r = TestResult(passed={"a"}, failed={"old", "new1", "x"}, crashed=False, output="out",
                   failures={"old": "AssertionError: 1 != 2", "new1": "TypeError: f is not a function"})
    found = findings_of_tests(r, new_ids={"new1", "new2"}, old_ids={"a", "old"})
    assert [(f.gate, f.summary) for f in found] == [
        ("regression", "1 test(s) that passed before your change now fail"),
        ("tests", "1 of the 2 target test(s) fail"),
        ("tests", "1 other test(s) fail"),
        ("tests", "1 target test(s) did not run")]
    assert found[0].where == ["old: AssertionError: 1 != 2"] and found[1].where == ["new1: TypeError: f is not a function"]
    crashed = findings_of_tests(TestResult(passed=set(), failed=set(), crashed=True, output="SyntaxError: x"), set(), set())
    assert crashed[0].gate == "crash" and "SyntaxError: x" in crashed[0].evidence


def test_repeat_counter_names_earlier_loops_that_ended_the_same_way():
    # run 20261212-005002 went regression, tests, regression, tests: every message said "first time"
    counter = RepeatCounter()
    regression = [Finding("regression", "12 test(s) that passed before your change now fail")]
    target = [Finding("tests", "1 of the 7 target test(s) fail")]
    assert counter.note(regression, 1) == 1 and counter.earlier == []
    assert counter.note(target, 2) == 1 and counter.earlier == []
    assert counter.note(regression, 3) == 1 and counter.earlier == [1]
    assert counter.note(target, 4) == 1 and counter.earlier == [2]
    assert counter.note(target, 5) == 2 and counter.earlier == [2]  # in a row: loop 4 is not "earlier"
    text = render(regression, 1, [1])
    assert text.startswith("Loop 1 ended with this same problem (tests that passed before) too")
    assert "Loop" not in render(regression, 1, [])
