"""Secrets scan for factory commits: key-shaped strings in added diff lines, plus gitleaks."""

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from factory.workspace import diff_text

_BOUNDARY = r"(?<![A-Za-z0-9_-])"

# (kind, pattern) in report order. Values are never stored or logged.
_KEY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_access_key", re.compile(_BOUNDARY + r"AKIA[0-9A-Z]{16}(?![0-9A-Za-z])")),
    ("groq_key", re.compile(_BOUNDARY + r"gsk_[A-Za-z0-9]{20,}")),
    ("openrouter_key", re.compile(_BOUNDARY + r"sk-or-[A-Za-z0-9_-]{20,}")),
    ("openai_key", re.compile(_BOUNDARY + r"sk-(?!or-)[A-Za-z0-9_-]{20,}")),
    (
        "github_token",
        re.compile(_BOUNDARY + r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    ("slack_token", re.compile(_BOUNDARY + r"xox[abprs]-[A-Za-z0-9-]{10,}")),
)

_ASSIGNED = re.compile(
    r"""(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*["'][^"'\s]{12,}["']""",
    re.IGNORECASE,
)
_ENV_READS = ("os.environ", "process.env", "getenv", "${")

# The local proxy key is a placeholder, not a secret.
_IGNORED_VALUES = ("sk-factory-local",)

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class SecretHit:
    path: str
    line: int  # line number in the post-image file
    kind: str


def _line_kinds(text: str) -> list[str]:
    for ignored in _IGNORED_VALUES:
        text = text.replace(ignored, "")
    kinds = [kind for kind, pattern in _KEY_PATTERNS if pattern.search(text)]
    if not any(marker in text for marker in _ENV_READS) and _ASSIGNED.search(text):
        kinds.append("assigned_secret")
    return kinds


def _post_image_path(header: str) -> str | None:
    """Path from a `+++ ` line, or None for /dev/null (deleted file)."""
    raw = header[4:].split("\t", 1)[0].strip()
    if raw == "/dev/null":
        return None
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    return raw.removeprefix("b/")


def _parse_diff(diff: str) -> tuple[list[SecretHit], set[str]]:
    """Return (hits on added lines, post-image paths of every changed file)."""
    hits: list[SecretHit] = []
    changed: set[str] = set()
    path: str | None = None
    in_hunk = False
    line_no = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                path = _post_image_path(raw)
                if path is not None:
                    changed.add(path)
                continue
            match = _HUNK.match(raw)
            if match:
                in_hunk, line_no = True, int(match.group(1))
            continue
        match = _HUNK.match(raw)
        if match:
            line_no = int(match.group(1))
            continue
        if raw.startswith("+"):
            if path is not None:
                hits.extend(SecretHit(path, line_no, kind) for kind in _line_kinds(raw[1:]))
            line_no += 1
        elif raw.startswith(" "):
            line_no += 1
        # "-" lines and "\ No newline at end of file" do not advance the post-image.
    return hits, changed


def scan_diff(diff: str) -> list[SecretHit]:
    """Scan added lines of a unified diff. Removed and context lines are ignored."""
    return _parse_diff(diff)[0]


def run_gitleaks(repo: Path, timeout_s: int = 120) -> list[SecretHit] | None:
    """Run gitleaks over the working tree; None when it is not installed or fails."""
    exe = shutil.which("gitleaks")
    if exe is None:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "gitleaks.json"
            subprocess.run(
                [
                    exe,
                    "detect",
                    "--no-git",
                    "--source",
                    str(repo),
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report),
                    "--exit-code",
                    "0",
                ],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            text = report.read_text(encoding="utf-8").strip()
        findings = json.loads(text) if text else []
        hits: list[SecretHit] = []
        root = repo.resolve()
        for item in findings or []:
            file = Path(item["File"])
            try:
                rel = file.resolve().relative_to(root)
            except ValueError:
                rel = file
            hits.append(SecretHit(rel.as_posix(), int(item["StartLine"]), str(item["RuleID"])))
        return hits
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def scan(repo: Path, base: str) -> list[SecretHit]:
    """Added-line scan of the diff against base plus gitleaks hits, de-duplicated.

    gitleaks scans the whole tree, so only its hits in files changed by the diff are
    kept; findings in untouched files predate this run and cannot be fixed by it.
    """
    hits, changed = _parse_diff(diff_text(repo, base))
    seen = set(hits)
    located = {(h.path, h.line) for h in hits}
    for hit in run_gitleaks(repo) or []:
        if hit.path not in changed or hit in seen or (hit.path, hit.line) in located:
            continue
        seen.add(hit)
        hits.append(hit)
    return hits


_ASSIGNED_VALUE = re.compile(
    r"""((?:password|passwd|secret|token|api[_-]?key)\w*["']?\s*[:=]\s*["']?)([^"'\s,;]{8,})""", re.IGNORECASE
)
_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_BEARER = re.compile(r"(\b(?:Bearer|Basic|token)\s+)[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)


def redact(text: str) -> str:
    """`text` with key-shaped strings, `secret = value` values and bearer tokens replaced by `[redacted]`; for log
    excerpts that leave the machine (auto-tickets). Same patterns as the scan, plus the value of an assignment."""
    text = _PEM_BLOCK.sub("[redacted]", text)
    for _kind, pattern in _KEY_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _ASSIGNED_VALUE.sub(lambda m: m.group(1) + "[redacted]", text)
    return _BEARER.sub(lambda m: m.group(1) + "[redacted]", text)


def format_hits(hits: list[SecretHit]) -> str:
    """One `path:line (kind)` line per hit; never the secret value."""
    return "\n".join(f"{h.path}:{h.line} ({h.kind})" for h in hits)
