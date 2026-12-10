"""Check every eval's hidden tests against a pristine repo and a reference solution.

Usage: uv run python evals/validate_hidden_tests.py [PRISTINE_PYTHON_REPO]

For each stem under evals/hidden_tests:

* the hidden tests must FAIL on the pristine repo (nothing passes, or the suite
  does not compile), and
* when ``evals/reference/<stem>.patch`` exists, the hidden tests must PASS once
  that patch is applied with ``git apply`` (every collected test passes).

Stems whose ``evals/requests/<stem>.toml`` names a repo that has a source tree
under ``evals/repos/`` (for example ``workspace/ts-shop`` -> ``evals/repos/ts-shop``)
are run in Node mode (jest; one ``npm ci`` in a temp copy, shared by all of
them). Every other stem runs pytest on a clone of the pristine TinyDB checkout
(default workspace/tinydb). Work happens in temp copies; the workspace and
evals/repos are never modified. Reference patches are required for Node stems
and for the multi-feature problem, optional for the older Python stems.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
HIDDEN_ROOT = HERE / "hidden_tests"
REQUESTS_ROOT = HERE / "requests"
REPOS_ROOT = HERE / "repos"
REFERENCE_ROOT = HERE / "reference"
DEFAULT_REPO = HERE.parent / "workspace" / "tinydb"
DEFAULT_HIDDEN_DEST = "tests/hidden"
# Stems that must have a reference patch even though they are Python.
REFERENCE_REQUIRED = {"05-multi-feature"}

_TS_DECL = re.compile(r"\b(?:it|test)\s*\(")


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )


def _which(name: str) -> str:
    return shutil.which(name) or name


def _count(output: str, word: str) -> int:
    m = re.search(rf"(\d+) {word}", output)
    return int(m.group(1)) if m else 0


def load_spec(stem: str) -> dict:
    """The optional evals/requests/<stem>.toml, as a dict (empty if absent)."""
    path = REQUESTS_ROOT / f"{stem}.toml"
    if not path.is_file():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def node_repo_for(spec: dict) -> Path | None:
    """evals/repos/<name> when the spec's repo names a source tree kept there."""
    repo = spec.get("repo")
    if not repo:
        return None
    candidate = REPOS_ROOT / Path(repo).name
    return candidate if candidate.is_dir() else None


def reference_patch(stem: str) -> Path | None:
    patch = REFERENCE_ROOT / f"{stem}.patch"
    return patch if patch.is_file() else None


def _copy_hidden(stem_dir: Path, dest: Path, suffixes: tuple[str, ...]) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for f in sorted(stem_dir.iterdir()):
        if f.is_file() and f.suffix in suffixes:
            shutil.copy2(f, dest / f.name)
            copied.append(dest / f.name)
    return copied


def _git_apply(patch: Path, cwd: Path, reverse: bool = False) -> str:
    """Apply (or reverse) a patch; return an error note, or '' on success."""
    args = [_which("git"), "apply", "--whitespace=nowarn"]
    if reverse:
        args.append("-R")
    res = _run(args + [str(patch)], cwd=cwd)
    return "" if res.returncode == 0 else f"git apply failed: {res.stderr.strip()}"


# ---------------------------------------------------------------- Python mode

def _pytest_counts(clone: Path, dest_rel: str) -> tuple[int, int, str]:
    res = _run(
        [sys.executable, "-m", "pytest", dest_rel, "-q", "-p", "no:cacheprovider"], cwd=clone
    )
    out = res.stdout + res.stderr
    collect_errors = _count(out, "error")
    passed = _count(out, "passed")
    failed = _count(out, "failed")
    note = ""
    if collect_errors or res.returncode in (2, 3, 4, 5):
        note = "COLLECTION/USAGE ERROR\n" + out[-2000:]
    return passed + failed + collect_errors, passed, note


def validate_stem(
    stem_dir: Path, pristine: Path, patch: Path | None = None, hidden_dest: str = DEFAULT_HIDDEN_DEST
) -> dict:
    """Python mode. Returns {"before": (collected, passed, note), "after": ... or None}."""
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "repo"
        res = _run(["git", "clone", "-q", "-c", "core.autocrlf=false", str(pristine), str(clone)])
        if res.returncode != 0:
            return {"before": (0, 0, f"clone failed: {res.stderr.strip()}"), "after": None}
        _copy_hidden(stem_dir, clone / hidden_dest, (".py",))
        before = _pytest_counts(clone, hidden_dest)
        after = None
        if patch is not None:
            err = _git_apply(patch, clone)
            after = (0, 0, err) if err else _pytest_counts(clone, hidden_dest)
        return {"before": before, "after": after}


# ------------------------------------------------------------------ Node mode

class NodeWorkspace:
    """One temp copy of a Node repo with dependencies installed, reused for every stem."""

    def __init__(self, source: Path, tmp: Path):
        self.root = tmp / source.name
        shutil.copytree(source, self.root, ignore=shutil.ignore_patterns("node_modules"))
        self.install_note = ""
        npm = _which("npm")
        res = _run([npm, "ci", "--no-audit", "--no-fund"], cwd=self.root)
        if res.returncode != 0:
            self.install_note = "npm ci failed:\n" + (res.stdout + res.stderr)[-2000:]

    def jest(self, target: str) -> tuple[int, int, int, str]:
        """Run jest on a path pattern. Returns (passed, failed, failed_suites, output tail)."""
        report = self.root / "jest-report.json"
        report.unlink(missing_ok=True)
        res = _run(
            [_which("npx"), "jest", "--ci", "--json", f"--outputFile={report}", target],
            cwd=self.root,
        )
        out = (res.stdout + res.stderr)[-2000:]
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0, 0, 0, "no jest report produced\n" + out
        return (
            data.get("numPassedTests", 0),
            data.get("numFailedTests", 0),
            data.get("numFailedTestSuites", 0),
            out,
        )


def count_ts_tests(files: list[Path]) -> int:
    return sum(len(_TS_DECL.findall(f.read_text(encoding="utf-8"))) for f in files)


def validate_node_stem(
    ws: NodeWorkspace, stem_dir: Path, patch: Path | None, hidden_dest: str
) -> dict:
    """Node mode on a prepared workspace; the workspace is left as it was found."""
    dest = ws.root / hidden_dest
    copied = _copy_hidden(stem_dir, dest, (".ts", ".tsx", ".js", ".mjs", ".cjs"))
    collected = count_ts_tests(copied)
    try:
        passed, failed, bad_suites, out = ws.jest(hidden_dest)
        before_note = ""
        if bad_suites and not failed:
            before_note = "suite did not compile (red for the right reason)"
        elif not collected:
            before_note = "NO TESTS FOUND"
        before = (collected, passed, before_note, out if passed else "")
        after = None
        if patch is not None:
            err = _git_apply(patch, ws.root)
            if err:
                after = (collected, 0, err, "")
            else:
                try:
                    passed, failed, bad_suites, out = ws.jest(hidden_dest)
                    note = "" if not (failed or bad_suites) else "reference run has failures\n" + out
                    after = (collected, passed, note, "")
                finally:
                    _git_apply(patch, ws.root, reverse=True)
        return {"before": before, "after": after}
    finally:
        shutil.rmtree(dest, ignore_errors=True)


# ----------------------------------------------------------------------- main

def _verdict(result: dict, need_reference: bool) -> tuple[bool, list[str]]:
    lines: list[str] = []
    bad = False
    collected, passed, note = result["before"][:3]
    ok_before = collected > 0 and passed == 0 and not note.startswith(("COLLECTION", "NO TESTS", "clone"))
    lines.append(
        f"  pristine : collected={collected} passed={passed} "
        f"[{'ok' if ok_before else 'PROBLEM'}]" + (f" ({note.splitlines()[0]})" if note and ok_before else "")
    )
    if not ok_before:
        bad = True
        if note:
            lines.append(note)
    after = result["after"]
    if after is None:
        if need_reference:
            bad = True
            lines.append("  reference: MISSING reference patch [PROBLEM]")
        else:
            lines.append("  reference: (no patch)")
    else:
        a_collected, a_passed, a_note = after[:3]
        ok_after = a_collected > 0 and a_passed == a_collected and not a_note
        lines.append(f"  reference: collected={a_collected} passed={a_passed} [{'ok' if ok_after else 'PROBLEM'}]")
        if not ok_after:
            bad = True
            if a_note:
                lines.append(a_note)
    return bad, lines


def main(argv: list[str]) -> int:
    pristine = Path(argv[1]) if len(argv) > 1 else DEFAULT_REPO
    stems = sorted(p for p in HIDDEN_ROOT.iterdir() if p.is_dir())
    bad = False
    node_ws: dict[Path, NodeWorkspace] = {}
    baselines: dict[Path, bool] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for stem in stems:
            spec = load_spec(stem.name)
            hidden_dest = spec.get("hidden_dest", DEFAULT_HIDDEN_DEST)
            patch = reference_patch(stem.name)
            node_repo = node_repo_for(spec)
            print(f"{stem.name}: [{'node' if node_repo else 'python'}]")
            if node_repo is not None:
                if node_repo not in node_ws:
                    node_ws[node_repo] = NodeWorkspace(node_repo, Path(tmp))
                ws = node_ws[node_repo]
                if ws.install_note:
                    print(ws.install_note)
                    bad = True
                    continue
                if node_repo not in baselines:
                    passed, failed, bad_suites, out = ws.jest("tests")
                    baseline_ok = passed > 0 and not failed and not bad_suites
                    baselines[node_repo] = baseline_ok
                    print(f"  baseline : {node_repo.name} own tests passed={passed} failed={failed} "
                          f"[{'ok' if baseline_ok else 'PROBLEM'}]")
                    if not baseline_ok:
                        print(out)
                        bad = True
                result = validate_node_stem(ws, stem, patch, hidden_dest)
                need_ref = True
            else:
                result = validate_stem(stem, pristine, patch, hidden_dest)
                need_ref = stem.name in REFERENCE_REQUIRED
            stem_bad, lines = _verdict(result, need_ref)
            print("\n".join(lines))
            bad = bad or stem_bad
    if bad:
        print("FAIL: a hidden test passes on the pristine repo, fails with its reference, or did not run")
        return 1
    print("OK: every hidden test fails on the pristine repo and passes with its reference patch")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
