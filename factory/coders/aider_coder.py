"""Coder that runs the Aider CLI against a repo, through the LiteLLM proxy."""

import shutil
import subprocess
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
from factory.usage import parse_aider_tokens_split


def find_aider() -> str:
    """Path to the aider uv tool; falls back to the bare name (resolved via PATH at spawn time)."""
    found = shutil.which("aider")
    if found:
        return found
    try:
        bin_dir = subprocess.run(
            ["uv", "tool", "dir", "--bin"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        bin_dir = ""
    return (shutil.which("aider", path=bin_dir) if bin_dir else None) or "aider"


def _exclude_aider_files(repo: Path) -> None:
    """Keep Aider's `.aider*` files (chat history, tags cache) out of `git status` without editing `.gitignore`."""
    exclude = repo / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if ".aider*" not in existing.splitlines():
        with exclude.open("a", encoding="utf-8", newline="\n") as f:
            f.write(("" if existing.endswith("\n") or not existing else "\n") + ".aider*\n")


class AiderCoder(CoderAdapter):
    def __init__(self, settings: Settings, log: RunLog):
        self.settings = settings
        self.log = log

    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        prompt = coder_prompt(task, plan, feedback, self.read_files, self.test_files, repo)
        env = child_env(self.settings, {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
        _exclude_aider_files(repo)
        with tempfile.TemporaryDirectory(prefix="factory-coder-") as tmp:
            message_file = Path(tmp) / "prompt.md"
            message_file.write_text(prompt, encoding="utf-8")
            cmd = [
                find_aider(),
                "--model",
                "openai/coder",
                "--openai-api-base",
                self.settings.proxy_url + "/v1",
                "--openai-api-key",
                self.settings.proxy_key,
                "--yes-always",
                "--no-auto-commits",
                "--no-check-update",
                "--no-show-model-warnings",
                "--no-analytics",
                "--no-suggest-shell-commands",
                # Aider would append `.aider*` to the repo's tracked .gitignore, and write CRLF on Windows
                # (turning every line of an edited file into a diff). Both are unwanted changes.
                "--no-gitignore",
                "--line-endings",
                "lf",
                "--map-tokens",
                "1024",
                "--edit-format",
                "diff",
                "--message-file",
                str(message_file),
                *[arg for path in [*self.read_files, *self.test_files] for arg in ("--read", str(path))],
                *task.files,
            ]
            outcome = run_with_timeout(cmd, env=env, timeout=self.settings.coder_timeout_s, cwd=repo)
        result = CoderResult(
            ok=outcome.returncode == 0 and not outcome.timed_out,
            timed_out=outcome.timed_out,
            log_tail=outcome.output[-LOG_TAIL_CHARS:],
        )
        sent, received = parse_aider_tokens_split(outcome.output)  # full output, not just the logged tail
        if sent or received:
            self.log.log("coder", "llm_call", alias="coder", prompt_tokens=sent, completion_tokens=received,
                         ok=result.ok, task=task.id, source="aider")
        self.log.log(
            "coder",
            "coder",
            coder="aider",
            task=task.id,
            ok=result.ok,
            timed_out=result.timed_out,
            returncode=outcome.returncode,
            log_tail=result.log_tail,
        )
        return result
