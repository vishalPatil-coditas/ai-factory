"""Aider's lint command for TypeScript repos: `python -m factory.typecheck FILE...` (Aider appends the edited file).

`tsc` given a file name ignores tsconfig.json, so this checks the whole project with `tsc --noEmit -p .` and shows
only the errors in the files Aider named. Errors elsewhere, such as the feature's tests calling code that does not
exist yet, are not the edit's fault and would only send the model after files it may not change.
Exit 1 with the errors when the named files have any, else 0; no tsc, a crash or a timeout also exit 0 (never block).
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TIMEOUT_S = 120
MAX_CHARS = 3000
_ERROR_LINE = re.compile(r"^(?P<path>[^\s(][^(]*)\(\d+,\d+\): error TS\d+:")


def _key(path: str) -> str:
    key = os.path.normpath(path).replace("\\", "/")
    return key.lower() if sys.platform == "win32" else key


def tsc_command(repo: Path) -> list[str] | None:
    local = shutil.which("tsc", path=str(repo / "node_modules" / ".bin"))
    if local:
        return [local]
    npx = shutil.which("npx")
    return [npx, "--no-install", "tsc"] if npx else None


def _names(line: str, wanted: set[str]) -> bool:
    """The error message quotes one of the files, e.g. "File '/run/repo/src/shipping.ts' is not a module"."""
    text = line.replace("\\", "/")
    text = text.lower() if sys.platform == "win32" else text
    return any(f"/{key}'" in text or f"'{key}'" in text for key in wanted)


def errors_for(output: str, files: list[str]) -> str:
    """The error lines of `output` (tsc --pretty false) in one of `files` or naming one, with their details."""
    wanted = {_key(f) for f in files}
    kept: list[str] = []
    keep = False
    for line in output.splitlines():
        match = _ERROR_LINE.match(line)
        if match:
            keep = _key(match.group("path")) in wanted or _names(line, wanted)
        elif not line.startswith((" ", "\t")):
            keep = False
        if keep:
            kept.append(line)
    return "\n".join(kept)[:MAX_CHARS]


# Errors that say the project's type setup does not cover the code, never that a feature is missing: a test file
# that uses Node built-ins in a package without Node's types, or a test runner's globals without its types. The
# feature's code can never fix these, so new tests that cause them are the Test Writer's to fix (run
# 20261212-134502: a hold-out test imported node:fs in the frontend, every test passed, and only the build check at
# the end failed, which blocked the merge).
SETUP_CODES = frozenset({"TS2580", "TS2582", "TS2591", "TS2592", "TS2593", "TS2688"})
_ANY_ERROR = re.compile(r"(?P<path>[^\s(:]+\.[cm]?[jt]sx?)\(\d+,\d+\): error (?P<code>TS\d+): (?P<msg>.*)")
_NODE_MODULE = re.compile(r"Cannot find module 'node:")


def _same_file(reported: str, rel: str) -> bool:
    """`reported` is relative to the package tsc ran in (a monorepo prints src/x.ts for packages/web/src/x.ts) or
    absolute; `rel` is relative to the repo root."""
    a, b = _key(reported), _key(rel)
    return a == b or b.endswith("/" + a) or a.endswith("/" + b)


def setup_errors(output: str, files: list[str]) -> list[str]:
    """The type errors in one of `files` that only the test code can fix (SETUP_CODES, or an import of a `node:`
    module tsc has no types for), one line each, prefixes such as turbo's `pkg:typecheck: ` removed."""
    found: list[str] = []
    for line in output.splitlines():
        match = _ANY_ERROR.search(line)
        if not match or not any(_same_file(match.group("path"), f) for f in files):
            continue
        if match.group("code") in SETUP_CODES or (match.group("code") == "TS2307"
                                                   and _NODE_MODULE.search(match.group("msg"))):
            found.append(match.group(0).strip())
    return list(dict.fromkeys(found))


def main(argv: list[str], repo: Path | None = None) -> int:
    repo = repo or Path.cwd()
    cmd = tsc_command(repo)
    if not argv or cmd is None:
        return 0
    try:
        proc = subprocess.run([*cmd, "--noEmit", "-p", ".", "--pretty", "false"], cwd=repo, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    found = errors_for(proc.stdout + proc.stderr, argv)
    if not found:
        return 0
    print(found)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
