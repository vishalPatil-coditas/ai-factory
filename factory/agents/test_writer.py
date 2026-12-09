"""Test Writer agent: plan -> new test files written into the repo."""

import json
from pathlib import Path

from pydantic import Field, field_validator, model_validator

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, TestFile, TestFiles

TESTS_DIR = "tests"


def _check_path(raw: str, repo: Path) -> str:
    """Return the normalised path, or raise ValueError describing why it is not allowed."""
    path = raw.replace("\\", "/")
    parts = path.split("/")
    if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        raise ValueError(f"test path must be relative to the repo: {raw!r}")
    if ".." in parts:
        raise ValueError(f"test path must not contain '..': {raw!r}")
    if parts[0] != TESTS_DIR or len(parts) < 2:
        raise ValueError(f"test files must live under {TESTS_DIR}/: {raw!r}")
    name = parts[-1]
    if not (name.startswith("test_factory_") and name.endswith(".py")):
        raise ValueError(f"test file name must match test_factory_*.py: {raw!r}")
    if (repo / path).exists():
        raise ValueError(f"test file already exists, choose a new name: {raw!r}")
    return path


def _validating_models(repo: Path) -> type[TestFiles]:
    """Build TestFiles subclasses that validate paths against this repo."""

    class _File(TestFile):
        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return _check_path(value, repo)

    class _Files(TestFiles):
        files: list[_File] = Field(min_length=1)

        @model_validator(mode="after")
        def _unique(self) -> "_Files":
            paths = [f.path for f in self.files]
            if len(paths) != len(set(paths)):
                raise ValueError("test file paths must be unique within one reply")
            return self

    return _Files


def write_tests(
    plan: Plan,
    context: str,
    repo: Path,
    llm: LLMClient,
    feedback: str | None,
    retries: int,
) -> list[Path]:
    """Ask the model for new test files, validate them, write them, return absolute paths."""
    prompt = prompts.load(
        "test_writer",
        plan=plan.model_dump_json(indent=2),
        context=context,
        feedback=(
            f"\nPrevious attempt failed with this output. Fix the tests so this does not recur:\n{feedback}\n"
            if feedback
            else ""
        ),
        schema=json.dumps(TestFiles.model_json_schema()),
    )
    result = llm.complete_json(
        "planner",
        [{"role": "user", "content": prompt}],
        _validating_models(repo),
        agent="test_writer",
        retries=retries,
    )
    written: list[Path] = []
    for file in result.files:
        target = repo / file.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(file.content, encoding="utf-8", newline="\n")
        written.append(target)
    return written


def remove_tests(paths: list[Path]) -> None:
    """Delete previously written test files (missing files are ignored)."""
    for path in paths:
        path.unlink(missing_ok=True)


MAX_DIFF_CHARS = 12000


def _revising_models(owned: set[str]) -> type[TestFiles]:
    """TestFiles subclass that accepts exactly the owned paths, each once."""

    class _File(TestFile):
        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            path = value.replace("\\", "/")
            if path not in owned:
                raise ValueError(f"{value!r} is not one of your test files; allowed: {sorted(owned)}")
            return path

    class _Files(TestFiles):
        files: list[_File] = Field(min_length=1)

        @model_validator(mode="after")
        def _same_set(self) -> "_Files":
            paths = [f.path for f in self.files]
            if len(paths) != len(set(paths)) or set(paths) != owned:
                raise ValueError(f"return each of these files exactly once, with full contents: {sorted(owned)}")
            return self

    return _Files


def revise_tests(
    plan: Plan,
    context: str,
    repo: Path,
    llm: LLMClient,
    files: list[Path],
    failures: str,
    diff: str,
    retries: int,
) -> list[Path]:
    """Ask the model to rewrite its own test files once; only those files may be returned."""
    owned = {Path(f).relative_to(repo).as_posix() for f in files}
    current = "\n\n".join(
        f"File: {rel}\n```python\n{(repo / rel).read_text(encoding='utf-8')}\n```" for rel in sorted(owned)
    )
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n[diff truncated]"
    prompt = prompts.load(
        "test_writer_revise",
        plan=plan.model_dump_json(indent=2),
        context=context,
        tests=current,
        failures=failures,
        diff=diff or "(no source changes)",
        schema=json.dumps(TestFiles.model_json_schema()),
    )
    result = llm.complete_json(
        "planner",
        [{"role": "user", "content": prompt}],
        _revising_models(owned),
        agent="test_writer",
        retries=retries,
    )
    written: list[Path] = []
    for file in result.files:
        target = repo / file.path
        target.write_text(file.content, encoding="utf-8", newline="\n")
        written.append(target)
    return written
