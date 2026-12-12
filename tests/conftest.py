import subprocess
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    """A tiny git repo (path contains a space) with one commit and 2 passing tests."""
    repo = tmp_path / "my repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8", newline="\n")
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\n\n\n"
        "def test_add():\n    assert add(1, 2) == 3\n\n\n"
        "def test_add_negative():\n    assert add(-1, -2) == -3\n",
        encoding="utf-8",
    )
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8", newline="\n")
    _git(repo, "init")
    _git(repo, "config", "user.name", "factory")
    _git(repo, "config", "user.email", "factory@example.com")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "-m", "initial")
    return repo


@pytest.fixture(autouse=True)
def _no_security_tools(monkeypatch):
    """The security gate never runs a real semgrep / pip-audit / npm in tests (they may need network)."""
    from factory import security

    monkeypatch.setattr(security, "_which", lambda name: None)


@pytest.fixture(autouse=True)
def _no_factory_floor(monkeypatch, tmp_path_factory):
    """Runs in tests never report to a Factory Floor URL from the developer's own `.env` or shell."""
    from factory import floor

    monkeypatch.setattr(floor, "ENV_FILE", tmp_path_factory.mktemp("floor") / "no.env")
    for name in (floor.URL_VAR, floor.TOKEN_VAR, floor.REPO_VAR, floor.DEPLOY_VAR):
        monkeypatch.delenv(name, raising=False)
