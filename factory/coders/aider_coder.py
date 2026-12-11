"""Coder that runs the Aider CLI against a repo, through the LiteLLM proxy."""

import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from factory.coders.base import (
    LOG_TAIL_CHARS,
    PROVIDER_ERROR,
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


MAX_PROVIDER_EVENTS = 20  # provider error lines logged per Coder call


def lint_args(repo: Path, enabled: bool = True) -> list[str]:
    """`--lint-cmd` for a TypeScript repo: after each edit Aider type-checks the project (`factory.typecheck`, which
    shows only the edited file's errors) and the model fixes a compile error in the same session, instead of a
    whole loop and a revert. Python needs nothing: Aider's own linter already compiles .py files."""
    if not enabled or not (repo / "tsconfig.json").is_file():
        return []
    cmd = subprocess.list2cmdline([sys.executable]) if sys.platform == "win32" else shlex.quote(sys.executable)
    check = f"{cmd} -m factory.typecheck"
    return ["--lint-cmd", f"typescript: {check}", "--lint-cmd", f"tsx: {check}", "--auto-lint"]


class AiderCoder(CoderAdapter):
    def __init__(self, settings: Settings, log: RunLog):
        self.settings = settings
        self.log = log

    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        prompt = coder_prompt(task, plan, feedback, self.read_files, self.test_files, repo)
        # unbuffered, so a provider error line reaches the watcher at once and the Coder stops there
        env = child_env(self.settings, {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"})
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
                # Aider fetches every URL it sees in the message (the rules name docs and a package registry):
                # an outbound request nobody asked for, and the page text eats the context window
                "--no-detect-urls",
                # Aider would append `.aider*` to the repo's tracked .gitignore, and write CRLF on Windows
                # (turning every line of an edited file into a diff). Both are unwanted changes.
                "--no-gitignore",
                "--line-endings",
                "lf",
                "--map-tokens",
                str(self.settings.coder_map_tokens),
                "--edit-format",
                "diff",
                "--message-file",
                str(message_file),
                *lint_args(repo, self.settings.coder_typecheck),
                *[arg for path in [*self.read_files, *self.test_files] for arg in ("--read", str(path))],
                *task.files,
            ]
            outcome = run_with_timeout(cmd, env=env, timeout=self.settings.coder_timeout_s, cwd=repo,
                                       abort_on=PROVIDER_ERROR)
        result = CoderResult(
            ok=outcome.returncode == 0 and not outcome.timed_out and not outcome.aborted,
            timed_out=outcome.timed_out,
            log_tail=outcome.output[-LOG_TAIL_CHARS:],
            provider_error=outcome.aborted,
        )
        # every provider error Aider printed (also the ones it got past) counts as a failed model call, so the
        # status's rate-limit counter sees the Coder's too
        errors = [line.strip()[:500] for line in outcome.output.splitlines() if PROVIDER_ERROR.search(line)]
        if outcome.aborted and outcome.aborted not in errors:
            errors.append(outcome.aborted)
        for error in errors[:MAX_PROVIDER_EVENTS]:
            self.log.log("coder", "llm_call", alias="coder", ok=False, task=task.id, source="aider",
                         error=f"rate limit or request too large: {error}")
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
            provider_error=result.provider_error or None,
            returncode=outcome.returncode,
            log_tail=result.log_tail,
        )
        return result
