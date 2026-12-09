import subprocess

from factory.agents.analyst import build_context
from tests.fakes import FakeLLM


def _commit(repo, message):
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "--no-verify", "-m", message], cwd=repo, check=True, capture_output=True
    )


def test_build_context_indexes_symbols(mini_repo, tmp_path):
    llm = FakeLLM({"analyst": ["Conventions: plain functions. Test command: pytest", "unused"]})
    cache = tmp_path / "cache"
    out = build_context(mini_repo, llm, cache)
    assert "def add(a, b)" in out
    assert "Conventions: plain functions" in out
    assert "def test_add" not in out
    assert llm.calls == [("cheap", "analyst")]

    again = build_context(mini_repo, llm, cache)
    assert again == out
    assert len(llm.calls) == 1
    assert len(list(cache.glob("*.md"))) == 1


def test_build_context_skips_tests_and_unparsable(mini_repo, tmp_path):
    (mini_repo / "broken.py").write_text("def (:\n", encoding="utf-8")
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "test_thing.py").write_text("def thing_case(): pass\n", encoding="utf-8")
    (mini_repo / "pkg" / "thing_test.py").write_text("def other_thing(): pass\n", encoding="utf-8")
    (mini_repo / "pkg" / "mod.py").write_text(
        "class Foo:\n    def run(self, x: int) -> int: ...\n    def _hidden(self): ...\n\n"
        "def _private(): ...\n",
        encoding="utf-8",
    )
    _commit(mini_repo, "more")
    out = build_context(mini_repo, FakeLLM({"analyst": ["summary"]}), tmp_path / "cache")
    assert "class Foo" in out
    assert "def run(self, x: int) -> int" in out
    assert "_hidden" not in out and "_private" not in out
    assert "thing_case" not in out and "other_thing" not in out
    assert "could not parse" in out.lower()
    assert out.rstrip().endswith("summary")


def test_index_capped_at_300_lines(mini_repo, tmp_path):
    (mini_repo / "big.py").write_text(
        "".join(f"def f{i}(): ...\n" for i in range(500)), encoding="utf-8"
    )
    _commit(mini_repo, "big")
    out = build_context(mini_repo, FakeLLM({"analyst": ["s"]}), tmp_path / "c")
    assert "def f0()" in out
    assert "def f499()" not in out
