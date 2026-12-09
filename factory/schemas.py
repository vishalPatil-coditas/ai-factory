"""Pydantic models exchanged between agents."""

import re

from pydantic import BaseModel, Field, field_validator

_DRIVE = re.compile(r"^[A-Za-z]:")


def _safe_path(raw: str) -> str:
    path = raw.replace("\\", "/")
    if path.startswith("/") or _DRIVE.match(path):
        raise ValueError(f"path must be relative to the repo: {raw!r}")
    if ".." in path.split("/"):
        raise ValueError(f"path must not contain '..': {raw!r}")
    return path


class Task(BaseModel):
    id: str
    description: str
    files: list[str]

    @field_validator("files")
    @classmethod
    def _check_files(cls, files: list[str]) -> list[str]:
        return [_safe_path(f) for f in files]


class Plan(BaseModel):
    summary: str
    acceptance_criteria: list[str] = Field(min_length=1)
    tasks: list[Task] = Field(min_length=1, max_length=6)
    test_plan: list[str]
    assumptions: list[str]


class ReviewResult(BaseModel):
    approved: bool
    required_changes: list[str]


class TestFile(BaseModel):
    __test__ = False  # not a pytest test class

    path: str
    content: str


class TestFiles(BaseModel):
    __test__ = False

    files: list[TestFile] = Field(min_length=1)
