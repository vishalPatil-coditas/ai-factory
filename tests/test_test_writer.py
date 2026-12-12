import json
from pathlib import Path

import pytest

from factory.agents.test_writer import remove_tests, revise_tests, write_tests
from factory.errors import FactoryError
from factory.agents.test_writer import WrittenTests
from factory.schemas import Plan
from factory.stacks import BUILTIN
from tests.fakes import FakeLLM

PY = BUILTIN["python-pytest"]
NODE = BUILTIN["node-jest"]

PLAN = Plan(
    summary="Add subtract",
    acceptance_criteria=["subtract(3, 1) == 2"],
    tasks=[{"id": "t1", "description": "add subtract", "files": ["calc.py"]}],
    test_plan=["test subtract"],
    assumptions=[],
)

CONTENT = "from calc import subtract\n\n\ndef test_subtract():\n    assert subtract(3, 1) == 2\n"


def reply(*paths: str) -> str:
    return json.dumps({"files": [{"path": p, "content": CONTENT} for p in paths]})


def test_write_tests_creates_files(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    target = mini_repo / "tests" / "test_factory_feature.py"
    assert paths == [target]
    assert target.read_text(encoding="utf-8") == CONTENT
    assert llm.calls[0] == ("planner", "test_writer")


def test_write_tests_rejects_existing_or_outside(mini_repo: Path):
    llm = FakeLLM(
        {
            "test_writer": [
                reply("tests/test_calc.py"),
                reply("calc_test.py"),
                reply("tests/test_factory_feature.py"),
            ]
        }
    )
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    assert [p.name for p in paths] == ["test_factory_feature.py"]
    assert not (mini_repo / "calc_test.py").exists()
    assert "def test_add()" in (mini_repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert len(llm.calls) == 3


@pytest.mark.parametrize(
    "bad",
    [
        "../tests/test_factory_x.py",
        "tests/../test_factory_x.py",
        "/tmp/tests/test_factory_x.py",
        "C:/tests/test_factory_x.py",
        "tests/test_other.py",
        "src/factory_x.py",  # not a test path for the profile
        "tests\\..\\test_factory_x.py",
    ],
)
def test_write_tests_rejects_bad_paths(mini_repo: Path, bad: str):
    llm = FakeLLM({"test_writer": [reply(bad)] * 2})
    with pytest.raises(FactoryError):
        write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=2, profile=PY, example="")
    assert not list(mini_repo.rglob("test_factory_*.py"))


def test_write_tests_rejects_duplicate_paths_in_one_reply(mini_repo: Path):
    llm = FakeLLM(
        {
            "test_writer": [
                reply("tests/test_factory_a.py", "tests\\test_factory_a.py"),
                reply("tests/test_factory_a.py"),
            ]
        }
    )
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    assert len(paths) == 1
    assert len(llm.calls) == 2


def test_write_tests_accepts_backslash_path_and_nested_dir(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests\\sub\\test_factory_a.py")]})
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    assert paths == [mini_repo / "tests" / "sub" / "test_factory_a.py"]
    assert paths[0].is_file()


def test_write_tests_writes_lf_line_endings(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    (path,) = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    assert b"\r" not in path.read_bytes()


def test_write_tests_puts_feedback_in_prompt(mini_repo: Path):
    seen: list[str] = []

    class Spy(FakeLLM):
        def complete(self, alias, messages, agent):
            seen.append(messages[0]["content"])
            return super().complete(alias, messages, agent)

    llm = Spy({"test_writer": [reply("tests/test_factory_feature.py")]})
    write_tests(
        PLAN, "CTX", mini_repo, llm, feedback="ImportError: cannot import subtract", retries=3,
        profile=PY, example="",
    )
    assert "ImportError: cannot import subtract" in seen[0]
    assert "subtract(3, 1) == 2" in seen[0]


def test_write_tests_prompt_requires_lazy_import_of_new_symbols(mini_repo: Path):
    seen: list[str] = []

    class Spy(FakeLLM):
        def complete(self, alias, messages, agent):
            seen.append(messages[0]["content"])
            return super().complete(alias, messages, agent)

    llm = Spy({"test_writer": [reply("tests/test_factory_feature.py")]})
    write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="")
    assert "Any NEW symbol the feature introduces" in seen[0]
    assert "INSIDE each test function, never at module top level" in seen[0]


def test_remove_tests(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    remove_tests(paths)
    assert not paths[0].exists()
    remove_tests(paths)  # already gone: no error


NEW_CONTENT = "from calc import subtract\n\n\ndef test_subtract():\n    assert subtract(5, 2) == 3\n"


def _owned(mini_repo: Path) -> list[Path]:
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    return write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible


def revision(*paths: str, content: str = NEW_CONTENT) -> str:
    return json.dumps({"files": [{"path": p, "content": content} for p in paths]})


def test_revise_tests_overwrites_owned_files(mini_repo: Path):
    files = _owned(mini_repo)
    llm = FakeLLM({"test_writer": [revision("tests/test_factory_feature.py")]})
    out = revise_tests(PLAN, "CTX", mini_repo, llm, files, "FAILED test_subtract", "diff --git a b", retries=3, profile=PY)
    assert out == files
    assert files[0].read_text(encoding="utf-8") == NEW_CONTENT
    assert b"\r" not in files[0].read_bytes()
    assert llm.calls == [("planner", "test_writer")]


def test_revise_tests_rejects_path_not_owned(mini_repo: Path):
    files = _owned(mini_repo)
    llm = FakeLLM(
        {
            "test_writer": [
                revision("tests/test_calc.py"),  # pre-existing test: not owned
                revision("tests/test_factory_feature.py", "tests/test_factory_other.py"),  # extra file
                revision("tests/test_factory_other.py"),  # not in files
                revision("tests/test_factory_feature.py"),
            ]
        }
    )
    revise_tests(PLAN, "CTX", mini_repo, llm, files, "f", "d", retries=4, profile=PY)
    assert len(llm.calls) == 4
    assert "def test_add()" in (mini_repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert not (mini_repo / "tests" / "test_factory_other.py").exists()
    assert files[0].read_text(encoding="utf-8") == NEW_CONTENT


def test_revise_tests_requires_every_owned_file(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_a.py", "tests/test_factory_b.py")]})
    files = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="").visible
    assert len(files) == 2
    llm2 = FakeLLM({"test_writer": [revision("tests/test_factory_a.py")] * 2})
    with pytest.raises(FactoryError):
        revise_tests(PLAN, "CTX", mini_repo, llm2, files, "f", "d", retries=2, profile=PY)


def test_revise_tests_prompt_has_tests_failures_and_diff(mini_repo: Path):
    files = _owned(mini_repo)
    seen: list[str] = []

    class Spy(FakeLLM):
        def complete(self, alias, messages, agent):
            seen.append(messages[0]["content"])
            return super().complete(alias, messages, agent)

    llm = Spy({"test_writer": [revision("tests/test_factory_feature.py")]})
    revise_tests(PLAN, "CTX", mini_repo, llm, files, "FAIL-MARKER", "DIFF-MARKER", retries=3, profile=PY)
    assert "FAIL-MARKER" in seen[0]
    assert "DIFF-MARKER" in seen[0]
    assert "assert subtract(3, 1) == 2" in seen[0]  # the current test source
    assert "tests/test_factory_feature.py" in seen[0]


def reply2(files: list[str], holdout: list[str] | None = None, content: str = CONTENT) -> str:
    body: dict = {"files": [{"path": p, "content": content} for p in files]}
    if holdout is not None:
        body["holdout_files"] = [{"path": p, "content": content} for p in holdout]
    return json.dumps(body)


def _write_node(tmp_path: Path, llm: FakeLLM, retries: int = 1) -> WrittenTests:
    repo = tmp_path / "node repo"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "cart.ts").write_text("export const x = 1;\n", encoding="utf-8")
    return write_tests(PLAN, "CTX", repo, llm, feedback=None, retries=retries, profile=NODE, example="")


def test_write_tests_node_paths_valid(tmp_path: Path):
    llm = FakeLLM({"test_writer": [reply2(["src/factory_cart.test.ts"])]})
    out = _write_node(tmp_path, llm)
    assert [p.name for p in out.visible] == ["factory_cart.test.ts"]
    assert out.visible[0].is_file()
    for bad in ("src/cart.ts", "src/cart.test.ts", "src/FACTORY.txt"):
        llm = FakeLLM({"test_writer": [reply2([bad])]})
        with pytest.raises(FactoryError):
            _write_node(tmp_path, llm)
    # a test path without "factory" in the basename is rejected
    with pytest.raises(FactoryError):
        _write_node(tmp_path, FakeLLM({"test_writer": [reply2(["src/cart.test.ts"])]}))
    # basename check is case-insensitive
    out = _write_node(tmp_path, FakeLLM({"test_writer": [reply2(["src/Factory_Cart2.spec.ts"])]}))
    assert out.visible[0].name == "Factory_Cart2.spec.ts"


def test_write_tests_returns_holdout(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply2(["tests/test_factory_a.py"], ["tests/test_factory_a_holdout.py"])]})
    out = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=1, profile=PY, example="")
    assert out.visible == [mini_repo / "tests" / "test_factory_a.py"]
    assert out.holdout == [mini_repo / "tests" / "test_factory_a_holdout.py"]
    assert out.holdout[0].read_text(encoding="utf-8") == CONTENT


def test_holdout_name_must_contain_holdout(mini_repo: Path):
    llm = FakeLLM(
        {
            "test_writer": [
                reply2(["tests/test_factory_a.py"], ["tests/test_factory_edge.py"]),
                reply2(["tests/test_factory_a.py"], ["tests/test_other_holdout.py"]),  # no "factory"
                reply2(["tests/test_factory_a.py"], ["tests/test_factory_a_holdout.py"]),
            ]
        }
    )
    out = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="")
    assert len(llm.calls) == 3
    assert out.holdout[0].name == "test_factory_a_holdout.py"


def test_holdout_optional(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply2(["tests/test_factory_a.py"])]})
    out = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=1, profile=PY, example="")
    assert out.holdout == []
    assert len(out.visible) == 1


def test_duplicate_path_across_groups_rejected(mini_repo: Path):
    llm = FakeLLM(
        {
            "test_writer": [
                reply2(["tests/test_factory_holdout.py"], ["tests/test_factory_holdout.py"]),
                reply2(["tests/test_factory_a.py"], ["tests/test_factory_a_holdout.py"]),
            ]
        }
    )
    out = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=2, profile=PY, example="")
    assert len(llm.calls) == 2
    assert out.holdout[0].name == "test_factory_a_holdout.py"


def test_prompt_mentions_stack_and_example(tmp_path: Path):
    seen: list[str] = []

    class Spy(FakeLLM):
        def complete(self, alias, messages, agent):
            seen.append(messages[0]["content"])
            return super().complete(alias, messages, agent)

    llm = Spy({"test_writer": [reply2(["src/factory_cart.test.ts"])]})
    repo = tmp_path / "r"
    repo.mkdir()
    write_tests(PLAN, "CTX", repo, llm, feedback=None, retries=1, profile=NODE, example="EXAMPLE-MARKER body")
    prompt = seen[0]
    assert NODE.name in prompt
    assert " ".join(NODE.test_cmd) in prompt
    assert "EXAMPLE-MARKER body" in prompt
    assert NODE.test_writer_hints in prompt
    assert "pytest" not in prompt.lower()
    assert "Fixed contract" in prompt
    assert "hold-out" in prompt.lower() or "holdout" in prompt.lower()


def test_revise_tests_rejects_holdout_files(mini_repo: Path):
    files = _owned(mini_repo)
    llm = FakeLLM(
        {
            "test_writer": [
                reply2(["tests/test_factory_feature.py"], ["tests/test_factory_x_holdout.py"]),
                revision("tests/test_factory_feature.py"),
            ]
        }
    )
    revise_tests(PLAN, "CTX", mini_repo, llm, files, "f", "d", retries=2, profile=PY)
    assert len(llm.calls) == 2
    assert not (mini_repo / "tests" / "test_factory_x_holdout.py").exists()


def test_test_writer_prompts_show_the_contract_once(mini_repo: Path):
    plan = PLAN.model_copy(update={"contract": ["subtract(a, b) -> int"]})
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_contract.py")]})
    write_tests(plan, "CTX", mini_repo, llm, feedback=None, retries=1, profile=PY, example="")
    prompt = llm.prompts[0][1]
    assert "Fixed contract (use these names exactly):\n- subtract(a, b) -> int" in prompt
    assert '"contract"' not in prompt.split("Respond with JSON")[0]  # not repeated inside the plan JSON
    assert "public entry point" in prompt and "exact error message" in prompt

    files = _owned(mini_repo)
    llm = FakeLLM({"test_writer": [revision("tests/test_factory_feature.py")]})
    revise_tests(plan, "CTX", mini_repo, llm, files, "FAIL", "DIFF", retries=1, profile=PY)
    assert "Fixed contract (use these names exactly):\n- subtract(a, b) -> int" in llm.prompts[0][1]


def test_test_writer_prompts_number_the_criteria_for_ac_tags(mini_repo: Path):
    plan = PLAN.model_copy(update={"acceptance_criteria": ["subtract(5, 3) returns 2", "subtract(0, 0) returns 0"]})
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_tags.py")]})
    write_tests(plan, "CTX", mini_repo, llm, feedback=None, retries=1, profile=PY, example="")
    prompt = llm.prompts[0][1]
    assert "AC1. subtract(5, 3) returns 2\nAC2. subtract(0, 0) returns 0" in prompt
    assert "test_ac2_" in prompt and "AC tag" in prompt
    assert '"acceptance_criteria"' not in prompt.split("Respond with JSON")[0]  # listed once, numbered

    files = _owned(mini_repo)
    llm = FakeLLM({"test_writer": [revision("tests/test_factory_feature.py")]})
    revise_tests(plan, "CTX", mini_repo, llm, files, "FAIL", "DIFF", retries=1, profile=PY)
    assert "AC2. subtract(0, 0) returns 0" in llm.prompts[0][1] and "AC tag" in llm.prompts[0][1]


def _plan_for(*files: str) -> Plan:
    return Plan(summary="s", acceptance_criteria=["a"], test_plan=[], assumptions=[],
                tasks=[{"id": "t1", "description": "d", "files": list(files)}])


def test_plan_sources_shows_existing_source_files_only(mini_repo: Path):
    from factory.agents.test_writer import plan_sources
    out = plan_sources(mini_repo, _plan_for("calc.py", "tests/test_calc.py", "new_module.py", "calc.py"), PY)
    calc = (mini_repo / "calc.py").read_text(encoding="utf-8")
    assert out == f"File: calc.py\n```\n{calc}\n```"  # once, without the test file or the missing file


def test_plan_sources_also_shows_the_files_the_contract_names(mini_repo: Path, tmp_path: Path):
    from factory.agents.test_writer import plan_sources
    (mini_repo / "view.py").write_text("VIEW = 1\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("SECRET = 1\n", encoding="utf-8")
    plan = _plan_for("calc.py").model_copy(update={"contract": [
        "view.py", "calc.py", "Card", "tests/test_calc.py", "../outside.py", str(tmp_path / "outside.py")]})
    out = plan_sources(mini_repo, plan, PY)
    assert out.index("File: calc.py") < out.index("File: view.py\n```\nVIEW = 1\n")  # task files first, once each
    assert out.count("File: calc.py") == 1
    assert "SECRET" not in out and "test_calc" not in out  # nothing outside the repo, no test files


def test_plan_sources_cuts_long_files_and_caps_the_total(mini_repo: Path, monkeypatch):
    from factory.agents import test_writer
    monkeypatch.setattr(test_writer, "MAX_SOURCE_CHARS", 10)
    monkeypatch.setattr(test_writer, "MAX_SOURCES_CHARS", 30)  # room for one cut file
    (mini_repo / "a.py").write_text("x" * 50, encoding="utf-8")
    (mini_repo / "b.py").write_text("y" * 50, encoding="utf-8")
    out = test_writer.plan_sources(mini_repo, _plan_for("a.py", "b.py"), PY)
    assert "File: a.py\n```\n" + "x" * 10 + "\n[file cut here]\n```" in out
    assert "File: b.py\n(not shown: too long to include)" in out
    assert "yyy" not in out


def test_write_tests_puts_the_sources_in_the_prompt(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="",
                sources="File: calc.py\nSOURCE-TEXT")
    assert "File: calc.py\nSOURCE-TEXT" in llm.prompts[0][1]
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_other.py")]})
    write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3, profile=PY, example="")
    assert "(none of the files the plan changes exists yet)" in llm.prompts[0][1]
