"""Check that every hidden test FAILS on pristine TinyDB.

Usage: uv run python evals/validate_hidden_tests.py [PRISTINE_REPO]

For each request stem under evals/hidden_tests, clone the pristine repo into a
temp dir, copy that stem's hidden tests into tests/hidden/, run pytest, and
report collected/passed counts. Exits non-zero if any hidden test passes on
pristine TinyDB or if a stem's tests fail to collect.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
HIDDEN_ROOT = HERE / "hidden_tests"
DEFAULT_REPO = HERE.parent / "workspace" / "tinydb"


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def _count(output: str, word: str) -> int:
    m = re.search(rf"(\d+) {word}", output)
    return int(m.group(1)) if m else 0


def validate_stem(stem_dir: Path, pristine: Path) -> tuple[int, int, str]:
    """Return (collected, passed, note) for one request stem."""
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "repo"
        res = _run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(pristine), str(clone)])
        if res.returncode != 0:
            return 0, 0, f"clone failed: {res.stderr.strip()}"
        dest = clone / "tests" / "hidden"
        dest.mkdir(parents=True, exist_ok=True)
        for f in stem_dir.glob("*.py"):
            shutil.copy2(f, dest / f.name)
        res = _run(
            [sys.executable, "-m", "pytest", "tests/hidden", "-q", "-p", "no:cacheprovider"],
            cwd=clone,
        )
        out = res.stdout + res.stderr
        collect_errors = _count(out, "error")
        passed = _count(out, "passed")
        failed = _count(out, "failed")
        collected = passed + failed + collect_errors
        note = ""
        if collect_errors or res.returncode in (2, 3, 4, 5):
            note = "COLLECTION/USAGE ERROR\n" + out[-2000:]
        return collected, passed, note


def main(argv: list[str]) -> int:
    pristine = Path(argv[1]) if len(argv) > 1 else DEFAULT_REPO
    stems = sorted(p for p in HIDDEN_ROOT.iterdir() if p.is_dir())
    bad = False
    for stem in stems:
        collected, passed, note = validate_stem(stem, pristine)
        status = "ok" if (collected > 0 and passed == 0 and not note) else "PROBLEM"
        print(f"{stem.name}: collected={collected} passed={passed} [{status}]")
        if note:
            print(note)
        if status != "ok":
            bad = True
    if bad:
        print("FAIL: a hidden test passes on pristine TinyDB or failed to collect")
        return 1
    print("OK: every hidden test fails on pristine TinyDB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
