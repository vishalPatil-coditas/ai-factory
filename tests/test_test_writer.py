import json
from pathlib import Path

import pytest

from factory.agents.test_writer import remove_tests, write_tests
from factory.errors import FactoryError
from factory.schemas import Plan
from tests.fakes import FakeLLM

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
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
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
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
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
        "src/tests/test_factory_x.py",
        "tests\\..\\test_factory_x.py",
    ],
)
def test_write_tests_rejects_bad_paths(mini_repo: Path, bad: str):
    llm = FakeLLM({"test_writer": [reply(bad)] * 2})
    with pytest.raises(FactoryError):
        write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=2)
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
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
    assert len(paths) == 1
    assert len(llm.calls) == 2


def test_write_tests_accepts_backslash_path_and_nested_dir(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests\\sub\\test_factory_a.py")]})
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
    assert paths == [mini_repo / "tests" / "sub" / "test_factory_a.py"]
    assert paths[0].is_file()


def test_write_tests_writes_lf_line_endings(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    (path,) = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
    assert b"\r" not in path.read_bytes()


def test_write_tests_puts_feedback_in_prompt(mini_repo: Path):
    seen: list[str] = []

    class Spy(FakeLLM):
        def complete(self, alias, messages, agent):
            seen.append(messages[0]["content"])
            return super().complete(alias, messages, agent)

    llm = Spy({"test_writer": [reply("tests/test_factory_feature.py")]})
    write_tests(
        PLAN, "CTX", mini_repo, llm, feedback="ImportError: cannot import subtract", retries=3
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
    write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
    assert "Any NEW symbol the feature introduces" in seen[0]
    assert "INSIDE each test function, never at module top level" in seen[0]


def test_remove_tests(mini_repo: Path):
    llm = FakeLLM({"test_writer": [reply("tests/test_factory_feature.py")]})
    paths = write_tests(PLAN, "CTX", mini_repo, llm, feedback=None, retries=3)
    remove_tests(paths)
    assert not paths[0].exists()
    remove_tests(paths)  # already gone: no error
