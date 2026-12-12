"""Test Writer agent: plan -> new test files (visible and hold-out) written into the repo."""

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from pydantic import Field, field_validator, model_validator

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, TestFile, TestFiles
from factory.stacks import StackProfile, is_test_path

NAME_MARKER = "factory"
HOLDOUT_MARKER = "holdout"


@dataclass
class WrittenTests:
    visible: list[Path]
    holdout: list[Path]


def _check_path(raw: str, repo: Path, profile: StackProfile, marker: str | None = None) -> str:
    """Return the normalised path, or raise ValueError describing why it is not allowed."""
    path = raw.replace("\\", "/")
    parts = path.split("/")
    if path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        raise ValueError(f"test path must be relative to the repo: {raw!r}")
    if ".." in parts:
        raise ValueError(f"test path must not contain '..': {raw!r}")
    if not is_test_path(profile, path):
        raise ValueError(
            f"{raw!r} is not a test file path for {profile.name} "
            f"(test file patterns: {', '.join(profile.test_globs)}; test folders: {', '.join(profile.test_dirs)})"
        )
    name = PurePosixPath(path).name
    if NAME_MARKER not in name.lower():
        raise ValueError(f"test file name must contain '{NAME_MARKER}': {raw!r}")
    if marker and marker not in name.lower():
        raise ValueError(f"hold-out test file name must contain '{marker}': {raw!r}")
    if (repo / path).exists():
        raise ValueError(f"test file already exists, choose a new name: {raw!r}")
    return path


def _validating_models(repo: Path, profile: StackProfile) -> type[TestFiles]:
    """Build TestFiles subclasses that validate paths against this repo and stack."""

    class _File(TestFile):
        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return _check_path(value, repo, profile)

    class _HoldoutFile(TestFile):
        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return _check_path(value, repo, profile, HOLDOUT_MARKER)

    class _Files(TestFiles):
        files: list[_File] = Field(min_length=1)
        holdout_files: list[_HoldoutFile] = []

        @model_validator(mode="after")
        def _holdout_by_name(self) -> "_Files":
            """A file named "holdout" is a hold-out file wherever the model put it (run 20261212-114318 listed it
            with the visible files, so the Coder saw it and it was committed as an ordinary test)."""
            misplaced = [f for f in self.files if HOLDOUT_MARKER in PurePosixPath(f.path).name.lower()]
            if misplaced:
                self.files = [f for f in self.files if f not in misplaced]
                self.holdout_files = [*self.holdout_files, *misplaced]
                if not self.files:
                    raise ValueError('every file in "files" is a hold-out file; "files" needs a visible test file')
            return self

        @model_validator(mode="after")
        def _unique(self) -> "_Files":
            paths = [f.path.lower() for f in [*self.files, *self.holdout_files]]
            if len(paths) != len(set(paths)):
                raise ValueError("test file paths must be unique across files and holdout_files")
            return self

    return _Files


def write_tests(
    plan: Plan,
    context: str,
    repo: Path,
    llm: LLMClient,
    feedback: str | None,
    retries: int,
    profile: StackProfile,
    example: str,
    sources: str = "",
    related: str = "",
) -> WrittenTests:
    """Ask the model for new test files, validate them, write them, return absolute paths."""
    prompt = prompts.load(
        "test_writer",
        stack=profile.name,
        test_cmd=" ".join(profile.test_cmd),
        hints=profile.test_writer_hints,
        example=example or "(the repository has no test file yet)",
        sources=sources or "(none of the files the plan changes exists yet)",
        related=related or "(none found)",
        plan=plan.model_dump_json(indent=2, exclude={"contract", "acceptance_criteria"}),
        contract=prompts.bullets(plan.contract),
        criteria=numbered_criteria(plan),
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
        _validating_models(repo, profile),
        agent="test_writer",
        retries=retries,
    )

    def write(group: list[TestFile]) -> list[Path]:
        written: list[Path] = []
        for file in group:
            target = repo / file.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(file.content, encoding="utf-8", newline="\n")
            written.append(target)
        return written

    return WrittenTests(visible=write(result.files), holdout=write(result.holdout_files))


MAX_SOURCE_CHARS = 12000  # one file the plan changes, as shown to the Test Writer
MAX_SOURCES_CHARS = 30000  # all of them together


def plan_sources(repo: Path, plan: Plan, profile: StackProfile) -> str:
    """The current text of the existing, non-test files the plan's tasks change, then of those its contract names,
    for the Test Writer.

    Without them it can only guess the shape of the code it tests (field order, names, module style). The contract
    names files the feature reads but does not change, such as the components that render a store's state (run
    20261212-144029: the Test Writer saw only the store and the page, guessed the page's markup, and wrote tests
    no correct change could pass). Long files are cut; files past the total cap are named but not shown.
    """
    parts: list[str] = []
    total = 0
    seen: set[str] = set()
    root = repo.resolve()
    for rel in (*(f for task in plan.tasks for f in task.files), *plan.contract):
        if rel in seen or is_test_path(profile, rel):
            continue
        seen.add(rel)
        path = repo / rel
        try:
            if not path.resolve().is_relative_to(root):  # a contract entry is text from the model
                continue
        except (OSError, ValueError):
            continue
        try:
            text = path.read_text(encoding="utf-8") if path.is_file() else None
        except (OSError, UnicodeDecodeError):
            text = None
        if text is None:
            continue
        if len(text) > MAX_SOURCE_CHARS:
            text = text[:MAX_SOURCE_CHARS] + "\n[file cut here]"
        if total + len(text) > MAX_SOURCES_CHARS:
            parts.append(f"File: {rel}\n(not shown: too long to include)")
            continue
        total += len(text)
        parts.append(f"File: {rel}\n```\n{text}\n```")
    return "\n\n".join(parts)


def numbered_criteria(plan: Plan) -> str:
    """The plan's acceptance criteria as "AC1. ..." lines; the tags the ledger matches tests on (factory/ledger.py)."""
    return "\n".join(f"AC{i}. {c}" for i, c in enumerate(plan.acceptance_criteria, 1))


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
        holdout_files: list[TestFile] = Field(default=[], max_length=0)  # hold-out files are never revised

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
    profile: StackProfile,
) -> list[Path]:
    """Ask the model to rewrite its own test files once; only those files may be returned."""
    owned = {Path(f).relative_to(repo).as_posix() for f in files}
    current = "\n\n".join(
        f"File: {rel}\n```\n{(repo / rel).read_text(encoding='utf-8')}\n```" for rel in sorted(owned)
    )
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n[diff truncated]"
    prompt = prompts.load(
        "test_writer_revise",
        stack=profile.name,
        test_cmd=" ".join(profile.test_cmd),
        hints=profile.test_writer_hints,
        plan=plan.model_dump_json(indent=2, exclude={"contract", "acceptance_criteria"}),
        contract=prompts.bullets(plan.contract),
        criteria=numbered_criteria(plan),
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
