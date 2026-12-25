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
    assert s.test_cmd == []  # empty = use the stack profile's command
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


def test_settings_constructible_directly():
    s = Settings(proxy_url="http://example:1")
    assert s.proxy_url == "http://example:1"
    assert s.test_cmd == []


def test_v2_defaults():
    s = Settings()
    assert s.stack == "auto"
    assert s.test_cmd == []
    assert (s.run_budget_s, s.feature_budget_s) == (10800, 2400)
    assert (s.question_timeout_s, s.status_interval_s, s.install_timeout_s) == (120, 180, 900)
    assert s.ask_questions is True
    assert s.status_export_path is None
    assert s.team_name == "promptstorm"
    assert (s.reviewer_max_rejections, s.max_features) == (2, 8)
    assert s.retry_failed_features is True
    assert s.push is False
    assert s.workspace_root == Path("workspace")
    assert s.rules_dir == Path("rules")
    assert s.prices_per_mtok == {}
    assert s.standards_check is True
    assert (s.build_check, s.build_timeout_s, s.pr, s.pr_review) == (True, 600, True, True)
    assert (s.merge, s.deploy, s.deploy_workflow, s.pr_base) == (False, False, "", "")
    assert (s.checks_timeout_s, s.deploy_timeout_s) == (900, 900)


def test_reporter_interval_s_is_gone(tmp_path):
    (tmp_path / "factory.toml").write_text("reporter_interval_s = 60\n")
    with pytest.raises(ValidationError, match="reporter_interval_s"):
        load_settings(tmp_path / "factory.toml")


def test_new_path_fields_resolve_against_toml_folder(tmp_path):
    (tmp_path / "factory.toml").write_text(
        'workspace_root = "ws"\nrules_dir = "rules"\nstatus_export_path = "out/status.json"\n'
    )
    s = load_settings(tmp_path / "factory.toml")
    assert s.workspace_root == tmp_path / "ws"
    assert s.rules_dir == tmp_path / "rules"
    assert s.status_export_path == tmp_path / "out" / "status.json"
    assert load_settings(_empty_toml(tmp_path / "e")).status_export_path is None


def _empty_toml(folder: Path) -> Path:
    folder.mkdir()
    (folder / "factory.toml").write_text("")
    return folder / "factory.toml"


def test_prices_per_mtok_loads_from_toml(tmp_path):
    (tmp_path / "factory.toml").write_text("[prices_per_mtok]\ncoder = 0.5\n")
    assert load_settings(tmp_path / "factory.toml").prices_per_mtok == {"coder": 0.5}


def test_factory_toml_v2_values():
    s = load_settings(Path(__file__).resolve().parent.parent / "factory.toml")
    assert (s.stack, s.team_name, s.status_interval_s) == ("auto", "promptstorm", 180)
    assert (s.run_budget_s, s.feature_budget_s) == (10800, 2400)
    assert s.test_cmd == []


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


@pytest.mark.parametrize("folder", ["/srv/specs", "../specs", "docs/../../specs", ".git/specs", "C:/specs", "~/specs"])
def test_spec_dir_has_to_be_a_folder_inside_the_repo(folder):
    with pytest.raises(ValidationError, match="folder inside the repo"):
        Settings(runs_root="runs", spec_dir=folder)


def test_spec_dir_is_kept_in_one_form():
    assert Settings(runs_root="runs").spec_dir == "docs/specs"
    assert Settings(runs_root="runs", spec_dir="notes\\specs/").spec_dir == "notes/specs"
    assert Settings(runs_root="runs", spec_dir="").spec_dir == ""


def test_size_is_standard_unless_factory_toml_says_so(tmp_path):
    assert Settings().size == "standard"
    (tmp_path / "factory.toml").write_text('size = "large"\n')
    assert load_settings(tmp_path / "factory.toml").size == "large"
    (tmp_path / "factory.toml").write_text('size = "huge"\n')
    with pytest.raises(ValidationError, match="size"):
        load_settings(tmp_path / "factory.toml")
