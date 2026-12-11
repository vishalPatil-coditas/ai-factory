"""Security gate: semgrep on added lines, dependency audits of added dependencies, feedback / waiver, skips."""

import json
from pathlib import Path

from factory import runner as runner_mod
from factory import security
from factory.config import Settings
from factory.proc import ProcessOutcome
from factory.security import (
    SecurityGate, added_lines, added_node_deps, added_python_deps, run_npm_audit, run_pip_audit, scan,
)
from factory.ship import merge_blockers, review_body
from factory.state import FeatureState
from tests.conftest import _git
from tests.test_orchestrator import (
    ADD, APPROVED, events, kinds, make_llm, run, settings_for, subjects, write,
)
from tests.fakes import FakeCoder

DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,3 @@
 import os
+import subprocess
 x = 1
@@ -10,0 +12,1 @@
+subprocess.call(cmd, shell=True)
"""


def semgrep_json(*results) -> str:
    return json.dumps({"results": [
        {"check_id": rule, "path": path, "start": {"line": line}, "extra": {"severity": sev, "message": "bad"}}
        for rule, path, line, sev in results], "errors": []})


class FakeTools:
    """Scripted outputs per tool name; records the commands."""

    def __init__(self, outputs: dict[str, str], code: int = 1):
        self.outputs, self.code, self.calls = outputs, code, []

    def __call__(self, cmd, cwd, timeout):
        self.calls.append(cmd)
        name = Path(cmd[0]).name
        return ProcessOutcome(returncode=self.code, output=self.outputs.get(name, ""), timed_out=False)


def tools_on(monkeypatch, *names):
    monkeypatch.setattr(security, "_which", lambda name: f"/usr/bin/{name}" if name in names else None)


# ---- scoping ----

def test_added_lines_per_file():
    assert added_lines(DIFF) == {"app.py": {2, 12}}


def test_added_dependencies_compare_the_manifests_with_the_base(mini_repo):
    (mini_repo / "requirements.txt").write_text("requests==2.0\n", encoding="utf-8")
    (mini_repo / "package.json").write_text(json.dumps({"dependencies": {"left-pad": "^1.0.0"}}), encoding="utf-8")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "-m", "deps")
    base = _git_head(mini_repo)
    (mini_repo / "requirements.txt").write_text("requests==2.0\nflask==0.12  # web\n# comment\n", encoding="utf-8")
    (mini_repo / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["pyyaml>=5"]\n'
                                              '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8")
    (mini_repo / "package.json").write_text(json.dumps({"dependencies": {"left-pad": "^1.0.0", "lodash": "4.17.4"},
                                                        "scripts": {"test": "jest"}}), encoding="utf-8")
    changed = ["requirements.txt", "pyproject.toml", "package.json"]
    assert added_python_deps(mini_repo, base, changed) == ["flask==0.12", "pyyaml>=5"]
    assert added_node_deps(mini_repo, base, changed) == ["lodash"]


def _git_head(repo):
    import subprocess
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


# ---- tools ----

def test_semgrep_keeps_only_findings_on_added_lines(mini_repo, monkeypatch):
    tools_on(monkeypatch, "semgrep")
    base = _git_head(mini_repo)
    (mini_repo / "calc.py").write_text(ADD + "import os\nos.system(cmd)\n", encoding="utf-8")
    fake = FakeTools({"semgrep": semgrep_json(("py.os-system", "calc.py", 3, "ERROR"), ("old.rule", "calc.py", 1, "ERROR"),
                                             ("py.info", "calc.py", 2, "INFO"))})
    result = scan(mini_repo, base, Settings(security_semgrep_config="rules.yml"), fake)
    assert [(f.rule, f.line, f.severity) for f in result.findings] == [("py.os-system", 3, "high"), ("py.info", 2, "low")]
    cmd = fake.calls[0]
    assert cmd[:4] == ["/usr/bin/semgrep", "scan", "--config", "rules.yml"] and "--metrics=off" in cmd
    assert cmd[-1] == "calc.py" and result.ran == ["semgrep"]


def test_missing_or_broken_tools_are_skipped_with_a_reason(mini_repo, monkeypatch):
    base = _git_head(mini_repo)
    (mini_repo / "calc.py").write_text(ADD + "x = 1\n", encoding="utf-8")
    (mini_repo / "requirements.txt").write_text("flask==0.12\n", encoding="utf-8")
    result = scan(mini_repo, base, Settings(), FakeTools({}))
    assert result.skipped == {"semgrep": "semgrep is not installed", "pip-audit": "pip-audit is not installed"}
    tools_on(monkeypatch, "semgrep", "pip-audit")
    result = scan(mini_repo, base, Settings(), FakeTools({"semgrep": "Traceback: boom"}, code=2))
    assert result.skipped["semgrep"].startswith("semgrep failed (exit 2)") and "pip-audit" in result.skipped


def test_pip_audit_vulns_are_high(tmp_path, monkeypatch):
    tools_on(monkeypatch, "pip-audit")
    out = json.dumps({"dependencies": [{"name": "flask", "version": "0.12", "vulns": [
        {"id": "PYSEC-2018-66", "fix_versions": ["0.12.3"]}]}, {"name": "ok", "version": "1", "vulns": []}]})
    found, why = run_pip_audit(tmp_path, ["flask==0.12"], 10, FakeTools({"pip-audit": out}))
    assert why == "" and [(f.rule, f.path, f.severity) for f in found] == [("PYSEC-2018-66", "flask", "high")]
    assert "fixed in 0.12.3" in found[0].message


def test_npm_audit_keeps_the_added_packages_and_what_they_pull_in(tmp_path, monkeypatch):
    tools_on(monkeypatch, "npm")
    found, why = run_npm_audit(tmp_path, ["lodash"], 10, FakeTools({}))
    assert found is None and "package-lock.json" in why
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    out = json.dumps({"vulnerabilities": {
        "lodash": {"severity": "critical", "via": [{"title": "Prototype pollution", "url": "GHSA-1"}],
                   "effects": [], "range": "<4.17.12"},
        "minimist": {"severity": "moderate", "via": [{"title": "x", "url": "GHSA-2"}], "effects": ["lodash"]},
        "old-thing": {"severity": "high", "via": [{"title": "y", "url": "GHSA-3"}], "effects": []}}})
    found, _ = run_npm_audit(tmp_path, ["lodash"], 10, FakeTools({"npm": out}))
    assert [(f.path, f.severity, f.rule) for f in found] == [("lodash", "critical", "GHSA-1"), ("minimist", "low", "GHSA-2")]


# ---- the gate ----

def test_gate_reverts_once_then_waives_and_logs_skips_once(mini_repo, monkeypatch):
    tools_on(monkeypatch, "semgrep")
    logged = []
    base = _git_head(mini_repo)
    (mini_repo / "calc.py").write_text(ADD + "import os\nos.system(cmd)\n", encoding="utf-8")
    fake = FakeTools({"semgrep": semgrep_json(("py.os-system", "calc.py", 3, "ERROR"), ("py.style", "calc.py", 2,
                                                                                        "WARNING"))})
    gate = SecurityGate(Settings(), lambda kind, **f: logged.append((kind, f)), fake)
    feedback = gate.check(mini_repo, base, 1)
    assert feedback.startswith("Security check") and "calc.py:3 [high] semgrep py.os-system" in feedback
    assert gate.check(mini_repo, base, 2) is None
    assert [k for k, _ in logged] == ["security_advisory", "security_found", "security_advisory", "security_waived"]

    logged.clear()
    tools_on(monkeypatch)
    quiet = SecurityGate(Settings(), lambda kind, **f: logged.append((kind, f)), fake)
    assert quiet.check(mini_repo, base, 1) is None and quiet.check(mini_repo, base, 2) is None
    assert logged == [("security_skipped", {"loop": 1, "tool": "semgrep", "reason": "semgrep is not installed"})]


def test_in_a_feature_a_high_finding_goes_back_to_the_coder(mini_repo, tmp_path, monkeypatch):
    tools_on(monkeypatch, "semgrep")
    unsafe = write("calc.py", ADD + "def mul(a, b): return eval(f'{a}*{b}')\n")
    safe = write("calc.py", ADD + "def mul(a, b): return a * b\n")
    answers = iter([semgrep_json(("py.eval", "calc.py", 2, "ERROR")), semgrep_json()])

    def fake(cmd, cwd, timeout):
        return ProcessOutcome(returncode=0, output=next(answers), timed_out=False)

    monkeypatch.setattr(security, "_default_runner", fake)
    coder = FakeCoder([unsafe, safe])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done" and out.loops == 2
    assert "calc.py:2 [high] semgrep py.eval" in coder.feedbacks[1]
    assert [e["reason"] for e in events(fc) if e["kind"] == "revert"] == ["security"]
    assert "factory: f1/1 green after loop 1" not in subjects(fc.repo)


def test_switched_off_never_scans(mini_repo, tmp_path, monkeypatch):
    tools_on(monkeypatch, "semgrep")
    monkeypatch.setattr(security, "_default_runner", lambda *a: (_ for _ in ()).throw(AssertionError("ran")))
    settings = settings_for(mini_repo, tmp_path, security_check=False)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([write("calc.py", ADD + "def mul(a, b): "
                                                                                 "return a * b\n")]), settings=settings)
    assert out.status == "done" and not any(k.startswith("security") for k in kinds(fc))


def test_waived_finding_blocks_merge_and_shows_in_review_and_report():
    events_ = [{"kind": "security_waived", "feature": "f1", "findings": ["calc.py:2 [high] semgrep py.eval"]},
               {"kind": "security_skipped", "tool": "pip-audit", "reason": "pip-audit is not installed"}]
    feats = [FeatureState(id="f1", title="Mul", status="done", reviewer_approved=True)]
    assert any("security finding was waived" in r for r in merge_blockers("full_green", feats, None, events_))
    assert "Security waived: calc.py:2 [high] semgrep py.eval" in review_body(feats, None, events_)
    section = "\n".join(runner_mod._security_section(events_))
    assert "f1 WAIVED (still in the code): calc.py:2" in section and "pip-audit: pip-audit is not installed" in section


def test_a_tool_outside_path_is_found_in_the_uv_tool_folder(tmp_path, monkeypatch):
    """A terminal opened before `uv tool install pip-audit` lacks ~/.local/bin on PATH; the gate still finds it."""
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    tool = bin_dir / "pip-audit"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert security._find_tool("pip-audit") == str(tool)
    assert security._find_tool("no-such-tool-xyz") is None


def test_semgrep_takes_comma_separated_configs(mini_repo, monkeypatch):
    tools_on(monkeypatch, "semgrep")
    base = _git_head(mini_repo)
    (mini_repo / "calc.py").write_text(ADD + "x = 1\n", encoding="utf-8")
    fake = FakeTools({"semgrep": semgrep_json()})
    scan(mini_repo, base, Settings(security_semgrep_config="p/default, p/owasp-top-ten"), fake)
    assert fake.calls[0][:6] == ["/usr/bin/semgrep", "scan", "--config", "p/default", "--config", "p/owasp-top-ten"]
