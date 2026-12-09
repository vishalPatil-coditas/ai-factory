"""Coder adapter interface, the coder prompt, and subprocess helpers."""

import os
import signal
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from factory.config import Settings
from factory.prompts import load
from factory.schemas import Plan, Task

LOG_TAIL_CHARS = 4000


@dataclass
class CoderResult:
    ok: bool
    timed_out: bool
    log_tail: str


class CoderAdapter(ABC):
    @abstractmethod
    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        """Implement `task` in `repo`; `feedback` carries failures from the previous attempt."""


def coder_prompt(task: Task, plan: Plan, feedback: str | None) -> str:
    return load(
        "coder",
        description=task.description,
        summary=plan.summary,
        criteria="\n".join(f"- {c}" for c in plan.acceptance_criteria),
        files="\n".join(f"- {f}" for f in task.files),
        feedback=f"Feedback from the previous attempt (fix these problems):\n{feedback}\n" if feedback else "",
    )


def child_env(settings: Settings, extra: dict[str, str]) -> dict[str, str]:
    """Environment for child processes: no API keys inherited, only what `extra` adds."""
    env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY" and not k.upper().endswith("_API_KEY")}
    env.update(extra)
    return env


@dataclass
class ProcessOutcome:
    returncode: int | None  # None when the process was killed on timeout
    output: str  # stdout and stderr, interleaved
    timed_out: bool


def _kill_tree(proc: subprocess.Popen) -> None:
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
        _kill_tree(proc)
        try:
            output, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            output = ""
        return ProcessOutcome(returncode=None, output=output or "", timed_out=True)
    return ProcessOutcome(returncode=proc.returncode, output=output or "", timed_out=False)
