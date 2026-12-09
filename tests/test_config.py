import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from factory.config import Settings, load_settings
from factory.errors import FactoryError


def test_load_settings_defaults(tmp_path):
    (tmp_path / "factory.toml").write_text('runs_root = "runs"\ntarget_repo = "workspace/tinydb"\n')
    s = load_settings(tmp_path / "factory.toml")
    assert s.runs_root == tmp_path / "runs"
    assert s.proxy_url == "http://127.0.0.1:4000"
    assert s.proxy_key == "sk-factory-local"
    assert s.coder == "openhands"
    assert (s.fix_loop_cap, s.test_writer_repairs, s.json_retries) == (5, 2, 3)
    assert s.test_cmd[0] == sys.executable
    assert s.test_revision_after_loops == 2
    assert s.coder_timeout_s == 300
    assert s.test_timeout_s == 600


def test_factory_toml_sets_short_coder_timeout():
    s = load_settings(Path(__file__).resolve().parent.parent / "factory.toml")
    assert s.coder_timeout_s == 300
    assert s.test_revision_after_loops == 2


def test_load_settings_rejects_unknown_coder(tmp_path):
    (tmp_path / "factory.toml").write_text('coder = "devin"\n')
    with pytest.raises(ValidationError):
        load_settings(tmp_path / "factory.toml")


def test_settings_constructible_directly_with_python_substituted():
    s = Settings(proxy_url="http://example:1")
    assert s.proxy_url == "http://example:1"
    assert s.test_cmd[0] == sys.executable
    assert "{python}" not in s.test_cmd


def test_runs_root_defaults_to_sibling_of_toml_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_RUNS_ROOT", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "factory.toml").write_text('target_repo = "workspace/tinydb"\n')
    s = load_settings(repo / "factory.toml")
    assert s.runs_root == repo.resolve() / ".." / "factory-runs"
    assert s.runs_root.resolve() == (tmp_path / "factory-runs").resolve()


def test_factory_toml_runs_root_is_sibling_of_repo(monkeypatch):
    monkeypatch.delenv("FACTORY_RUNS_ROOT", raising=False)
    root = Path(__file__).resolve().parent.parent
    s = load_settings(root / "factory.toml")
    assert s.runs_root.resolve() == (root.parent / "factory-runs").resolve()


def test_env_override_wins_for_runs_root(tmp_path, monkeypatch):
    (tmp_path / "factory.toml").write_text('runs_root = "runs"\n')
    other = tmp_path / "elsewhere"
    monkeypatch.setenv("FACTORY_RUNS_ROOT", str(other))
    assert load_settings(tmp_path / "factory.toml").runs_root == other


def test_drive_letter_path_on_non_windows_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_RUNS_ROOT", raising=False)
    monkeypatch.setattr("factory.config._on_windows", lambda: False)
    (tmp_path / "factory.toml").write_text('runs_root = "C:/Gen AI/factory-runs"\n')
    with pytest.raises(FactoryError, match="drive-letter"):
        load_settings(tmp_path / "factory.toml")


def test_drive_letter_path_on_windows_is_accepted(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_RUNS_ROOT", raising=False)
    monkeypatch.setattr("factory.config._on_windows", lambda: True)
    (tmp_path / "factory.toml").write_text('runs_root = "C:/Gen AI/factory-runs"\n')
    assert load_settings(tmp_path / "factory.toml").runs_root.name == "factory-runs"


def test_unknown_key_in_factory_toml_fails_loudly(tmp_path):
    (tmp_path / "factory.toml").write_text("fix_loop_capp = 3\n")  # typo
    with pytest.raises(ValidationError, match="fix_loop_capp"):
        load_settings(tmp_path / "factory.toml")
