import sys

import pytest
from pydantic import ValidationError

from factory.config import Settings, load_settings


def test_load_settings_defaults(tmp_path):
    (tmp_path / "factory.toml").write_text('runs_root = "runs"\ntarget_repo = "workspace/tinydb"\n')
    s = load_settings(tmp_path / "factory.toml")
    assert s.runs_root == tmp_path / "runs"
    assert s.proxy_url == "http://localhost:4000"
    assert s.proxy_key == "sk-factory-local"
    assert s.coder == "openhands"
    assert (s.fix_loop_cap, s.test_writer_repairs, s.json_retries) == (5, 2, 3)
    assert s.test_cmd[0] == sys.executable


def test_load_settings_rejects_unknown_coder(tmp_path):
    (tmp_path / "factory.toml").write_text('coder = "devin"\n')
    with pytest.raises(ValidationError):
        load_settings(tmp_path / "factory.toml")


def test_settings_constructible_directly_with_python_substituted():
    s = Settings(proxy_url="http://example:1")
    assert s.proxy_url == "http://example:1"
    assert s.test_cmd[0] == sys.executable
    assert "{python}" not in s.test_cmd
