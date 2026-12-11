"""Security gate before each green checkpoint commit: semgrep on the lines the diff adds, and a dependency audit
(pip-audit, npm audit) of the dependencies the diff adds. Deterministic: tools decide, no model.

Scoped to the feature's own change so pre-existing issues never block it: a semgrep finding counts only on an added
line of a changed file, and only dependencies that are new or changed in a manifest are audited (npm audit findings
are kept for those packages and the packages they pull in). A missing tool, a tool error or a timeout is never a
failure: it is reported as skipped (`security_skipped`, once per feature and tool) and the commit goes ahead.

Findings at or above `security_block_severity` (default high) go back to the Coder like the secrets and standards
feedback (`SecurityGate`, used by `factory/orchestrator.py`): the loop is reverted once per (tool, rule, path); a
finding the Coder keeps after that is waived (`security_waived`), reported, and blocks an automatic merge. Lower
findings are logged as advisory (`security_advisory`). pip-audit reports no severity, so a known vulnerability in a
newly added Python dependency counts as high.

semgrep's registry rulesets (`p/default`, the default `security_semgrep_config`) are downloaded on each run, so they
need network; point `security_semgrep_config` at a local rules file or folder to run offline. `--config auto` is never
used (it sends project metadata).
"""

import json
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from factory.proc import ProcessOutcome, run_with_timeout
from factory.secrets import _HUNK, _post_image_path
from factory.workspace import _git, diff_text

SEVERITIES = ("low", "medium", "high", "critical")
OUTPUT_TAIL = 300
def _find_tool(name: str) -> str | None:
    """`name` on PATH, else in the folders `uv tool install` and Homebrew use, which a terminal opened before the
    install may not have on its PATH (pip-audit lands in ~/.local/bin)."""
    found = shutil.which(name)
    if found:
        return found
    extra = [Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    return shutil.which(name, path=os.pathsep.join(str(p) for p in extra if p.is_dir()) or None)


_which = _find_tool  # patched in tests
Runner = Callable[[list[str], Path, float], ProcessOutcome]

_SKIP_DIRS = frozenset({"node_modules", "dist", "build", "out", "coverage", ".next", ".venv", "venv", "__pycache__",
                        "target", "vendor", ".git"})
_SCANNED_SUFFIXES = frozenset({".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".go", ".cs",
                               ".rb", ".php", ".rs", ".scala", ".swift", ".c", ".cc", ".cpp", ".h", ".sh", ".yml",
                               ".yaml", ".tf", ".html", ".vue", ".svelte"})


@dataclass(frozen=True)
class SecurityFinding:
    tool: str  # semgrep | pip-audit | npm-audit
    rule: str  # rule id or advisory id
    path: str  # file (semgrep) or package name (audits)
    line: int  # 0 for a dependency
    severity: str  # low | medium | high | critical
    message: str

    def short(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where} [{self.severity}] {self.tool} {self.rule}"


@dataclass
class SecurityScan:
    findings: list[SecurityFinding] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # tool -> why it did not run
    ran: list[str] = field(default_factory=list)


def rank(severity: str) -> int:
    return SEVERITIES.index(severity) if severity in SEVERITIES else 0


def _default_runner(cmd: list[str], cwd: Path, timeout: float) -> ProcessOutcome:
    from factory.verifier import _child_env  # the repo's tools never see our API keys

    return run_with_timeout(cmd, env=_child_env(), timeout=timeout, cwd=cwd)


# ---- what the diff adds ----

def added_lines(diff: str) -> dict[str, set[int]]:
    """Post-image line numbers of the added lines, per file."""
    out: dict[str, set[int]] = {}
    path: str | None = None
    in_hunk, line_no = False, 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                path = _post_image_path(raw)
                continue
            match = _HUNK.match(raw)
            if match:
                in_hunk, line_no = True, int(match.group(1))
            continue
        match = _HUNK.match(raw)
        if match:
            line_no = int(match.group(1))
        elif raw.startswith("+"):
            if path is not None:
                out.setdefault(path, set()).add(line_no)
            line_no += 1
        elif raw.startswith(" "):
            line_no += 1
    return out


def _show(repo: Path, base: str, rel: str) -> str:
    try:
        return _git(repo, "show", f"{base}:{rel}")
    except Exception:
        return ""


def _read(repo: Path, rel: str) -> str:
    try:
        return (repo / rel).read_text(encoding="utf-8")
    except OSError:
        return ""


_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _req_lines(text: str) -> set[str]:
    out = set()
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith(("#", "-")) and _REQ_NAME.match(line):
            out.add(line)
    return out


def _pyproject_reqs(text: str) -> set[str]:
    try:
        data = tomllib.loads(text) if text.strip() else {}
    except tomllib.TOMLDecodeError:
        return set()
    project = data.get("project") or {}
    reqs = set(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        reqs.update(group or [])
    poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
    for name, spec in poetry.items():
        if name.lower() != "python":
            reqs.add(f"{name}=={spec}" if isinstance(spec, str) and spec[:1].isdigit() else name)
    return {r for r in reqs if isinstance(r, str)}


def added_python_deps(repo: Path, base: str, changed: list[str]) -> list[str]:
    """Requirement specs that are new in requirements*.txt or pyproject.toml (new or changed lines)."""
    added: set[str] = set()
    for rel in changed:
        name = PurePosixPath(rel).name
        if name.startswith("requirements") and name.endswith(".txt"):
            added |= _req_lines(_read(repo, rel)) - _req_lines(_show(repo, base, rel))
        elif name == "pyproject.toml":
            added |= _pyproject_reqs(_read(repo, rel)) - _pyproject_reqs(_show(repo, base, rel))
    return sorted(added)


def _package_deps(text: str) -> dict[str, str]:
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        return {}
    deps: dict[str, str] = {}
    for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        section = data.get(key) if isinstance(data, dict) else None
        if isinstance(section, dict):
            deps.update({str(k): str(v) for k, v in section.items()})
    return deps


def added_node_deps(repo: Path, base: str, changed: list[str]) -> list[str]:
    """Package names that are new, or have a new version range, in any package.json."""
    added: set[str] = set()
    for rel in changed:
        if PurePosixPath(rel).name == "package.json" and not any(p in _SKIP_DIRS for p in PurePosixPath(rel).parts):
            before, after = _package_deps(_show(repo, base, rel)), _package_deps(_read(repo, rel))
            added |= {name for name, spec in after.items() if before.get(name) != spec}
    return sorted(added)


# ---- the tools ----

def _semgrep_severity(raw: str) -> str:
    raw = (raw or "").upper()
    if raw == "CRITICAL":
        return "critical"
    if raw in ("ERROR", "HIGH"):
        return "high"
    if raw in ("WARNING", "MEDIUM"):
        return "medium"
    return "low"


def run_semgrep(repo: Path, files: list[str], added: dict[str, set[int]], config: str, timeout: float,
                runner: Runner) -> tuple[list[SecurityFinding] | None, str]:
    exe = _which("semgrep")
    if exe is None:
        return None, "semgrep is not installed"
    configs = [arg for c in config.split(",") if c.strip() for arg in ("--config", c.strip())]
    cmd = [exe, "scan", *configs, "--json", "--metrics=off", "--quiet", "--disable-version-check", *files]
    out = runner(cmd, repo, timeout)
    if out.timed_out:
        return None, f"semgrep timed out after {int(timeout)}s"
    data = _first_json(out.output)
    if not isinstance(data, dict) or "results" not in data:
        return None, f"semgrep failed (exit {out.returncode}): {_tail(out.output)}"
    findings = []
    for item in data.get("results") or []:
        rel = str(item.get("path", "")).replace("\\", "/").removeprefix("./")
        line = int((item.get("start") or {}).get("line") or 0)
        if line not in added.get(rel, set()):
            continue  # not on a line this change added: pre-existing, never blocks the feature
        extra = item.get("extra") or {}
        findings.append(SecurityFinding("semgrep", str(item.get("check_id", "?")), rel, line,
                                        _semgrep_severity(str(extra.get("severity", ""))),
                                        " ".join(str(extra.get("message", "")).split())[:300]))
    return findings, ""


def run_pip_audit(repo: Path, reqs: list[str], timeout: float, runner: Runner) -> tuple[list[SecurityFinding] | None,
                                                                                      str]:
    exe = _which("pip-audit")
    if exe is None:
        return None, "pip-audit is not installed"
    with tempfile.TemporaryDirectory() as tmp:
        req_file = Path(tmp) / "requirements.txt"
        req_file.write_text("\n".join(reqs) + "\n", encoding="utf-8")
        out = runner([exe, "-r", str(req_file), "--format", "json", "--progress-spinner", "off"], repo, timeout)
    if out.timed_out:
        return None, f"pip-audit timed out after {int(timeout)}s"
    data = _first_json(out.output)
    deps = data.get("dependencies") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(deps, list):
        return None, f"pip-audit failed (exit {out.returncode}): {_tail(out.output)}"
    findings = []
    for dep in deps:
        for vuln in (dep.get("vulns") or []) if isinstance(dep, dict) else []:
            fixes = ", ".join(vuln.get("fix_versions") or []) or "none"
            findings.append(SecurityFinding("pip-audit", str(vuln.get("id", "?")), str(dep.get("name", "?")), 0, "high",
                                            f"{dep.get('name')} {dep.get('version', '')}: known vulnerability; "
                                            f"fixed in {fixes}"))
    return findings, ""


def run_npm_audit(repo: Path, packages: list[str], timeout: float, runner: Runner) -> tuple[
        list[SecurityFinding] | None, str]:
    exe = _which("npm")
    if exe is None:
        return None, "npm is not installed"
    if not (repo / "package-lock.json").exists():
        return None, "npm audit needs a package-lock.json"
    out = runner([exe, "audit", "--json"], repo, timeout)
    if out.timed_out:
        return None, f"npm audit timed out after {int(timeout)}s"
    data = _first_json(out.output)
    vulns = data.get("vulnerabilities") if isinstance(data, dict) else None
    if not isinstance(vulns, dict):
        return None, f"npm audit failed (exit {out.returncode}): {_tail(out.output)}"
    wanted = set(packages)
    findings = []
    for name, vuln in sorted(vulns.items()):
        if not isinstance(vuln, dict):
            continue
        effects = set(vuln.get("effects") or [])
        if name not in wanted and not effects & wanted:
            continue  # not brought in by this change
        via = [v for v in vuln.get("via") or [] if isinstance(v, dict)]
        advisory = str(via[0].get("url") or via[0].get("source") or "advisory") if via else "advisory"
        title = str(via[0].get("title", "")) if via else ""
        severity = str(vuln.get("severity", "low")).lower()
        findings.append(SecurityFinding("npm-audit", advisory, name, 0, severity if severity in SEVERITIES else "low",
                                        f"{name} {vuln.get('range', '')}: {title}".strip()[:300]))
    return findings, ""


def _first_json(text: str):
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text or ""):
        if ch in "{[":
            try:
                return decoder.raw_decode(text, i)[0]
            except ValueError:
                continue
    return None


def _tail(text: str) -> str:
    return " ".join((text or "").split())[-OUTPUT_TAIL:]


def _scanned(rel: str) -> bool:
    pure = PurePosixPath(rel)
    return pure.suffix in _SCANNED_SUFFIXES and not any(p in _SKIP_DIRS for p in pure.parts[:-1])


def scan(repo: Path, base: str, settings, runner: Runner | None = None) -> SecurityScan:
    """Every enabled check on the change from `base` to the working tree. Never raises for a tool problem."""
    runner = runner or _default_runner
    result = SecurityScan()
    added = added_lines(diff_text(repo, base))
    changed = sorted(added)
    timeout = settings.security_timeout_s
    if settings.security_semgrep:
        files = [rel for rel in changed if _scanned(rel) and (repo / rel).is_file()]
        if files:
            found, why = run_semgrep(repo, files, added, settings.security_semgrep_config, timeout, runner)
            _collect(result, "semgrep", found, why)
    if settings.security_dep_audit:
        reqs = added_python_deps(repo, base, changed)
        if reqs:
            found, why = run_pip_audit(repo, reqs, timeout, runner)
            _collect(result, "pip-audit", found, why)
        packages = added_node_deps(repo, base, changed)
        if packages:
            found, why = run_npm_audit(repo, packages, timeout, runner)
            _collect(result, "npm-audit", found, why)
    return result


def _collect(result: SecurityScan, tool: str, found: list[SecurityFinding] | None, why: str) -> None:
    if found is None:
        result.skipped[tool] = why
    else:
        result.ran.append(tool)
        result.findings += found


def format_findings(findings: list[SecurityFinding]) -> str:
    return "\n".join(f"- {f.short()}: {f.message}" for f in findings)


class SecurityGate:
    """The orchestrator's per-feature security check (state: what already cost a revert, what is waived)."""

    def __init__(self, settings, log: Callable[..., None], runner: Runner | None = None):
        self.settings, self.log, self.runner = settings, log, runner
        self.reverted: set[tuple[str, str, str]] = set()
        self.skip_logged: set[str] = set()

    def check(self, repo: Path, base: str, loop: int) -> str | None:
        """Coder feedback when this loop must be reverted, else None (commit)."""
        try:
            result = scan(repo, base, self.settings, self.runner)
        except Exception as exc:  # our tooling failed, not the code: never block the commit
            result = SecurityScan(skipped={"security": f"{type(exc).__name__}: {exc}"[:300]})
        for tool, why in result.skipped.items():
            if tool not in self.skip_logged:
                self.skip_logged.add(tool)
                self.log("security_skipped", loop=loop, tool=tool, reason=why)
        floor = rank(self.settings.security_block_severity)
        blocking = [f for f in result.findings if rank(f.severity) >= floor]
        advisory = [f for f in result.findings if rank(f.severity) < floor]
        if advisory:
            self.log("security_advisory", loop=loop, findings=[f.short() for f in advisory][:30])
        fresh = [f for f in blocking if (f.tool, f.rule, f.path) not in self.reverted]
        waived = [f for f in blocking if (f.tool, f.rule, f.path) in self.reverted]
        if fresh:
            self.reverted.update((f.tool, f.rule, f.path) for f in fresh)
            self.log("security_found", loop=loop, findings=[f.short() for f in fresh][:30])
            return ("Security check (fix these; for a dependency, pick a version without the vulnerability or "
                    "another library):\n" + format_findings(fresh))
        if waived:
            self.log("security_waived", loop=loop, findings=[f.short() for f in waived][:30])
        return None
