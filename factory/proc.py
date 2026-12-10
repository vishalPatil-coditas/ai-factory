"""Subprocess runner that kills the whole process tree on timeout.

On Windows `subprocess.run(timeout=)` kills only the `.cmd` shim (npx, mvn, gradlew.bat); node or java
grandchildren keep the pipes open and the call hangs past the timeout. Everything that runs a long
external command (coders, test runs, installs) goes through `run_with_timeout`.
"""

import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


def is_secret_env_name(name: str) -> bool:
    """Env names never passed to child processes: API keys, tokens, secrets and passwords."""
    upper = name.upper()
    return upper.endswith(("_API_KEY", "_TOKEN")) or "SECRET" in upper or "PASSWORD" in upper


@dataclass
class ProcessOutcome:
    returncode: int | None  # None when the process was killed on timeout
    output: str  # stdout and stderr, interleaved
    timed_out: bool


def kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    proc.kill()


def run_with_timeout(cmd: list[str], env: dict[str, str], timeout: float, cwd: Path | None = None) -> ProcessOutcome:
    """Run `cmd`; on timeout kill the whole process tree so no orphan is left behind."""
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=sys.platform != "win32",
    )
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            output = ""
        return ProcessOutcome(returncode=None, output=output or "", timed_out=True)
    except BaseException:
        # Ctrl-C, or SIGTERM (the CLI turns it into KeyboardInterrupt): the child sits in its own session on POSIX,
        # so nothing else would stop it and it could keep writing into the run repo
        kill_tree(proc)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        raise
    return ProcessOutcome(returncode=proc.returncode, output=output or "", timed_out=False)
