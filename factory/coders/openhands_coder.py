"""Coder that runs the OpenHands SDK agent in a child process."""

import sys
import tempfile
from pathlib import Path

from factory.coders.base import (
    LOG_TAIL_CHARS,
    CoderAdapter,
    CoderResult,
    child_env,
    coder_prompt,
    run_with_timeout,
)
from factory.config import Settings
from factory.events import RunLog
from factory.schemas import Plan, Task

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class OpenHandsCoder(CoderAdapter):
    def __init__(self, settings: Settings, log: RunLog):
        self.settings = settings
        self.log = log

    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        prompt = coder_prompt(task, plan, feedback, self.read_files, self.test_files, repo)
        env = child_env(
            self.settings,
            {
                "LLM_MODEL": "litellm_proxy/coder",
                "LLM_BASE_URL": self.settings.proxy_url,
                "LLM_API_KEY": self.settings.proxy_key,
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
            },
        )
        with tempfile.TemporaryDirectory(prefix="factory-coder-") as tmp:
            prompt_file = Path(tmp) / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8")
            cmd = [
                sys.executable,
                "-m",
                "factory.coders.openhands_worker",
                "--repo",
                str(repo),
                "--prompt-file",
                str(prompt_file),
            ]
            outcome = run_with_timeout(cmd, env=env, timeout=self.settings.coder_timeout_s, cwd=PROJECT_ROOT)
        result = CoderResult(
            ok=outcome.returncode == 0 and not outcome.timed_out,
            timed_out=outcome.timed_out,
            log_tail=outcome.output[-LOG_TAIL_CHARS:],
        )
        self.log.log(
            "coder",
            "coder",
            coder="openhands",
            task=task.id,
            ok=result.ok,
            timed_out=result.timed_out,
            returncode=outcome.returncode,
            log_tail=result.log_tail,
        )
        return result
