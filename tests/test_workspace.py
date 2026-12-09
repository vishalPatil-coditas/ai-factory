import os
import subprocess
import sys
from pathlib import Path

from factory import workspace


def _git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    ).stdout


def test_create_run_in_path_with_spaces(mini_repo, tmp_path):
    paths = workspace.create_run(mini_repo, tmp_path / "factory runs", "r1")
    assert paths.repo.exists()
    assert paths.repo == paths.run_dir / "repo"
    assert paths.events.name == "events.jsonl"
    assert paths.context.name == "CONTEXT.md"
    assert _git_out(paths.repo, "remote").strip() == ""
    assert workspace.head(paths.repo) == workspace.head(mini_repo)
    # clone must not rewrite line endings (system autocrlf may be true)
    assert workspace.snapshot(paths.repo)[1] == ""
    assert workspace.changed_files(paths.repo, workspace.head(paths.repo)) == []


def test_run_copy_ignores_build_artifacts(mini_repo, tmp_path):
    repo = workspace.create_run(mini_repo, tmp_path / "factory runs", "r1").repo
    base = workspace.head(repo)
    subprocess.run(
        [sys.executable, "-c", "import calc"], cwd=repo, check=True, env={**os.environ, "PYTHONPATH": str(repo)}
    )
    assert list(repo.rglob("__pycache__"))  # the interpreter really created one
    (repo / ".pytest_cache").mkdir()
    (repo / ".pytest_cache" / "x").write_text("x", encoding="utf-8")
    assert workspace.changed_files(repo, base) == []
    workspace.commit_all(repo, "artifacts")
    assert _git_out(repo, "ls-files").split() == ["calc.py", "pytest.ini", "tests/test_calc.py"]


def test_commit_and_reset(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b): return b + a\n", encoding="utf-8")
    sha = workspace.commit_all(mini_repo, "change")
    assert sha != base and sha == workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("broken\n", encoding="utf-8")
    (mini_repo / "junk.py").write_text("x = 1\n", encoding="utf-8")
    workspace.reset_hard(mini_repo, sha)
    assert (mini_repo / "calc.py").read_text(encoding="utf-8") == "def add(a, b): return b + a\n"
    assert not (mini_repo / "junk.py").exists()


def test_changed_files_includes_untracked(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b): return 0\n", encoding="utf-8")
    (mini_repo / "new.py").write_text("y = 2\n", encoding="utf-8")
    assert workspace.changed_files(mini_repo, base) == ["calc.py", "new.py"]
    diff = workspace.diff_text(mini_repo, base)
    assert "calc.py" in diff and "new.py" in diff


def test_changed_files_reports_both_paths_of_a_rename(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "tests" / "test_calc.py").rename(mini_repo / "calc_extra.py")
    subprocess.run(["git", "add", "-A"], cwd=mini_repo, check=True)  # staged: git detects the rename
    assert workspace.changed_files(mini_repo, base) == ["calc_extra.py", "tests/test_calc.py"]


def test_snapshot_detects_change(mini_repo):
    before = workspace.snapshot(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b): return 0\n", encoding="utf-8")
    assert workspace.snapshot(mini_repo) != before


def test_git_failure_is_factory_error(tmp_path):
    import pytest
    from factory.errors import FactoryError

    with pytest.raises(FactoryError, match="git"):
        workspace.head(tmp_path)


def test_new_run_id():
    rid = workspace.new_run_id(Path("requests/add-feature.md"))
    assert rid.endswith("-add-feature") and len(rid) == len("20260101-000000-add-feature")
