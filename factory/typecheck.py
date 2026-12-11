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
