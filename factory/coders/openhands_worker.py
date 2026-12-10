"""Child process that runs one OpenHands agent session in a repo.

Usage: python -m factory.coders.openhands_worker --repo DIR --prompt-file FILE
Config comes from env: LLM_MODEL, LLM_BASE_URL, LLM_API_KEY.
Exit code: 0 when the agent finished, 1 on an exception or any other final state.
"""

import argparse
import os
import sys
import threading
import traceback
from pathlib import Path

from collections.abc import Mapping
from dataclasses import dataclass

MAX_ITERATIONS = 30


def shell_hint(platform: str) -> str:
    """Name the shell and its text-search command, so the model does not guess the wrong one."""
    if platform == "win32":
        return "Windows PowerShell; find lines with Select-String"
    return "bash; find lines with grep -n"


def system_prompt(platform: str) -> str:
    return (
        "You are a software engineer working in a git repository (your current workspace). "
        "Call only the tools you are given, by their exact names: terminal, file_editor, finish. "
        f"Use file_editor to view and edit files and terminal to run commands ({shell_hint(platform)}). "
        "Never view a whole large file: locate the lines first, then use file_editor view with view_range. "
        "Make small edits. When the task is done, call finish with a one-line summary."
    )


# Groq's free tier allows 8000 tokens/minute for gpt-oss-120b, and a single request counts in full.
# OpenHands' stock system prompt is ~3.3k tokens, so use a compact one and cap the history.
MAX_OUTPUT_TOKENS = 2048
MAX_MESSAGE_CHARS = 6000  # truncates each tool observation (~1.5k tokens)
CONDENSER_MAX_EVENTS = 14
CLOSE_WAIT_S = 20


@dataclass(frozen=True)
class WorkerLimits:
    max_iterations: int = MAX_ITERATIONS
    max_output_tokens: int = MAX_OUTPUT_TOKENS
    max_message_chars: int = MAX_MESSAGE_CHARS
    condenser_events: int = CONDENSER_MAX_EVENTS


_LIMIT_ENV = {
    "max_iterations": "OPENHANDS_MAX_ITERATIONS",
    "max_output_tokens": "OPENHANDS_MAX_OUTPUT_TOKENS",
    "max_message_chars": "OPENHANDS_MAX_MESSAGE_CHARS",
    "condenser_events": "OPENHANDS_CONDENSER_EVENTS",
}


def worker_limits(env: Mapping[str, str] | None = None) -> WorkerLimits:
    """Limits from OPENHANDS_* env vars; unset or blank means the default, a bad value raises ValueError."""
    env = os.environ if env is None else env
    values = {}
    for field, name in _LIMIT_ENV.items():
        raw = (env.get(name) or "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(f"{name} must be a positive integer, got {raw!r}") from None
        if value <= 0:
            raise ValueError(f"{name} must be a positive integer, got {raw!r}")
        values[field] = value
    return WorkerLimits(**values)


def _kill_children() -> None:
    """Kill any process the agent's terminal left behind (best effort)."""
    try:
        import psutil

        for child in psutil.Process().children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except Exception:
        pass


def _close(conversation) -> None:
    """conversation.close() can hang on Windows; give it a bounded time."""
    thread = threading.Thread(target=conversation.close, daemon=True)
    thread.start()
    thread.join(CLOSE_WAIT_S)
    if thread.is_alive():
        print(f"[worker] conversation.close() still running after {CLOSE_WAIT_S}s; abandoning", flush=True)


def run(repo: Path, prompt: str) -> int:
    from openhands.sdk import LLM, Agent, Conversation, Tool
    from openhands.sdk.context.condenser import LLMSummarizingCondenser
    from openhands.tools.file_editor import FileEditorTool
    from openhands.tools.terminal import TerminalTool

    limits = worker_limits()
    llm = LLM(
        model=os.environ["LLM_MODEL"],
        base_url=os.environ["LLM_BASE_URL"],
        api_key=os.environ["LLM_API_KEY"],
        # Groq rejects OpenAI's prompt_cache_key ("property 'prompt_cache_key' is unsupported").
        capability_overrides={"supports_prompt_cache_key": False},
        max_output_tokens=limits.max_output_tokens,
        max_message_chars=limits.max_message_chars,
    )
    agent = Agent(
        llm=llm,
        tools=[Tool(name=TerminalTool.name), Tool(name=FileEditorTool.name)],
        system_prompt=system_prompt(sys.platform),
        condenser=LLMSummarizingCondenser(
            llm=llm.model_copy(update={"usage_id": "condenser"}), max_size=limits.condenser_events, keep_first=2
        ),
    )
    conversation = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=limits.max_iterations)
    try:
        conversation.send_message(prompt)
        conversation.run()
        status = conversation.state.execution_status
        print(f"[worker] final agent state: {status.value}", flush=True)
        return 0 if status.value == "finished" else 1
    finally:
        _close(conversation)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--prompt-file", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        prompt = args.prompt_file.read_text(encoding="utf-8")
        return run(args.repo, prompt)
    except BaseException:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    _kill_children()
    # Skip interpreter shutdown: non-daemon terminal threads can hang it on Windows.
    os._exit(code)
