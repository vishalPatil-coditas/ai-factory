import subprocess

from factory import cli
from factory.cli import parse_env_file


def test_parse_env_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text(
        "# comment\n\nGROQ_API_KEY=gsk_one\n  OPENROUTER_API_KEY = 'sk-or-two' \n"
        'QUOTED="three"\nEMPTY=\nNO_EQUALS_LINE\nEQ=a=b\n',
        encoding="utf-8",
    )
    assert parse_env_file(f) == {
        "GROQ_API_KEY": "gsk_one",
        "OPENROUTER_API_KEY": "sk-or-two",
        "QUOTED": "three",
        "EMPTY": "",
        "EQ": "a=b",
    }


def test_parse_env_file_tolerates_bom(tmp_path):
    f = tmp_path / ".env"
    f.write_bytes(b"\xef\xbb\xbfGROQ_API_KEY=gsk_one\r\nOTHER=x\r\n")
    assert parse_env_file(f) == {"GROQ_API_KEY": "gsk_one", "OTHER": "x"}


def _proxy_setup(monkeypatch, tmp_path, env_text):
    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "find_litellm", lambda: "litellm")
    captured = {}

    def fake_run(cmd, check, env):
        captured["cmd"] = cmd
        captured["env"] = env
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return captured


def test_cmd_proxy_passes_both_keys(monkeypatch, tmp_path):
    captured = _proxy_setup(monkeypatch, tmp_path, "GROQ_API_KEY=gsk_one\nOPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 0
    assert captured["env"]["GROQ_API_KEY"] == "gsk_one"
    assert captured["env"]["OPENROUTER_API_KEY"] == "sk-or-two"
    assert captured["cmd"][0] == "litellm"


def test_cmd_proxy_missing_groq_key(monkeypatch, tmp_path, capsys):
    captured = _proxy_setup(monkeypatch, tmp_path, "OPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 1
    err = capsys.readouterr().err
    assert "GROQ_API_KEY" in err and "sk-or-two" not in err
    assert "cmd" not in captured


def test_cmd_proxy_missing_openrouter_key_warns(monkeypatch, tmp_path, capsys):
    captured = _proxy_setup(monkeypatch, tmp_path, "GROQ_API_KEY=gsk_one\n")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert cli.main(["proxy"]) == 0
    err = capsys.readouterr().err
    assert "OPENROUTER_API_KEY" in err and "gsk_one" not in err
    assert "OPENROUTER_API_KEY" not in captured["env"]
