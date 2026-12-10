import shutil
import subprocess
from pathlib import Path

import pytest

from factory import secrets
from factory.secrets import SecretHit, format_hits, run_gitleaks, scan, scan_diff

# Fake key-shaped values are built by concatenation so this file holds no literal secrets.
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
GROQ = "gsk_" + "abcdefghij0123456789ABCD"
OPENROUTER = "sk-or-" + "v1-abcdef0123456789abcdef"
OPENAI = "sk-" + "proj_abcdefghij0123456789xyz"
GITHUB = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"
SLACK = "xoxb-" + "123456789012-abcdefghijkl"
PRIVATE = "-----BEGIN " + "RSA PRIVATE KEY-----"
ASSIGNED_VALUE = "hunter2hunter2hunter2"


def _diff(*added: str, path: str = "app.py", start: int = 1) -> str:
    body = "".join(f"+{line}\n" for line in added)
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +{start},{len(added)} @@\n"
        f"{body}"
    )


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        (PRIVATE, "private_key"),
        (f"key = {AWS}", "aws_access_key"),
        (f"KEY={GROQ}", "groq_key"),
        (f"KEY={OPENROUTER}", "openrouter_key"),
        (f"KEY={OPENAI}", "openai_key"),
        (f"TOKEN={GITHUB}", "github_token"),
        (f"TOKEN={SLACK}", "slack_token"),
        (f'password = "{ASSIGNED_VALUE}"', "assigned_secret"),
    ],
)
def test_detects_each_kind(line: str, kind: str) -> None:
    hits = scan_diff(_diff(line))
    assert [h.kind for h in hits] == [kind]
    assert hits[0].path == "app.py"
    assert hits[0].line == 1


def test_openrouter_is_not_also_openai() -> None:
    assert [h.kind for h in scan_diff(_diff(f"k={OPENROUTER}"))] == ["openrouter_key"]


def test_local_proxy_key_ignored() -> None:
    assert scan_diff(_diff('OPENAI_API_KEY = "sk-factory-local"')) == []


def test_ignores_removed_and_context_lines() -> None:
    diff = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,3 +1,2 @@\n"
        f" context = {AWS}\n"
        f"-old = {GROQ}\n"
        "+clean = 1\n"
    )
    assert scan_diff(diff) == []


def test_ignores_env_reads() -> None:
    diff = _diff(
        'api_key = os.environ["X"]',
        "const token = process.env.TOKEN",
        'secret = "${SECRET_VALUE_FROM_CI}"',
        'password = getenv("PASSWORD_VALUE_LONG")',
    )
    assert scan_diff(diff) == []


def test_short_literal_not_flagged() -> None:
    assert scan_diff(_diff('password = "x"')) == []


def test_line_numbers_from_hunk_headers() -> None:
    diff = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1,2 +10,4 @@\n"
        " keep\n"
        "-gone\n"
        "+plain\n"
        f"+k = {AWS}\n"
        " tail\n"
        "@@ -40,1 +50,2 @@\n"
        " ctx\n"
        f"+t = {GITHUB}\n"
    )
    hits = scan_diff(diff)
    assert [(h.path, h.line, h.kind) for h in hits] == [
        ("a.py", 12, "aws_access_key"),
        ("a.py", 51, "github_token"),
    ]


def test_multiple_files_and_deleted_file() -> None:
    diff = (
        _diff(f"a = {AWS}", path="one.py")
        + "diff --git a/gone.py b/gone.py\n"
        "deleted file mode 100644\n"
        "--- a/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        f"-x = {AWS}\n"
        + _diff(f"b = {GROQ}", path="dir/two.py")
    )
    assert [(h.path, h.kind) for h in scan_diff(diff)] == [
        ("one.py", "aws_access_key"),
        ("dir/two.py", "groq_key"),
    ]


def test_format_hits_never_contains_value() -> None:
    hits = scan_diff(_diff(f"k = {AWS}", f'password = "{ASSIGNED_VALUE}"'))
    out = format_hits(hits)
    assert out == "app.py:1 (aws_access_key)\napp.py:2 (assigned_secret)"
    assert AWS not in out
    assert ASSIGNED_VALUE not in out
    assert format_hits([]) == ""


def test_gitleaks_absent_returns_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert run_gitleaks(tmp_path) is None


def test_gitleaks_failure_returns_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "gitleaks")

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("nope")

    monkeypatch.setattr(subprocess, "run", boom)
    assert run_gitleaks(tmp_path) is None


def test_gitleaks_report_mapped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "gitleaks")
    seen: dict[str, list[str]] = {}

    def fake_run(argv: list[str], **_k: object) -> subprocess.CompletedProcess[str]:
        seen["argv"] = argv
        report = Path(argv[argv.index("--report-path") + 1])
        file_json = str(tmp_path / "cfg.txt").replace("\\", "\\\\")
        report.write_text(
            '[{"File": "' + file_json + '", "StartLine": 7, '
            '"RuleID": "generic-api-key", "Secret": "S3CR3T"}]',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    hits = run_gitleaks(tmp_path)
    assert hits == [SecretHit("cfg.txt", 7, "generic-api-key")]
    assert "--no-git" in seen["argv"]


def test_scan_combines_and_dedupes(monkeypatch: pytest.MonkeyPatch, mini_repo: Path) -> None:
    (mini_repo / "cfg.py").write_text(f"k = {AWS}\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(
        secrets,
        "run_gitleaks",
        lambda _repo, timeout_s=120: [
            SecretHit("cfg.py", 1, "aws_access_key"),
            SecretHit("cfg.py", 1, "aws-access-token"),
            SecretHit("cfg.py", 2, "generic-api-key"),
        ],
    )
    assert scan(mini_repo, _head(mini_repo)) == [
        SecretHit("cfg.py", 1, "aws_access_key"),
        SecretHit("cfg.py", 2, "generic-api-key"),
    ]


def test_scan_drops_gitleaks_hits_in_unchanged_files(
    monkeypatch: pytest.MonkeyPatch, mini_repo: Path
) -> None:
    (mini_repo / "cfg.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(
        secrets,
        "run_gitleaks",
        lambda _repo, timeout_s=120: [
            SecretHit("calc.py", 1, "generic-api-key"),  # tracked, not in the diff
            SecretHit("fixtures/.env", 3, "generic-api-key"),  # not in the diff
            SecretHit("cfg.py", 1, "generic-api-key"),  # in the diff
        ],
    )
    assert scan(mini_repo, _head(mini_repo)) == [SecretHit("cfg.py", 1, "generic-api-key")]


def test_scan_without_gitleaks(monkeypatch: pytest.MonkeyPatch, mini_repo: Path) -> None:
    (mini_repo / "cfg.py").write_text(f"k = {GROQ}\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(secrets, "run_gitleaks", lambda _repo, timeout_s=120: None)
    assert scan(mini_repo, _head(mini_repo)) == [SecretHit("cfg.py", 1, "groq_key")]
