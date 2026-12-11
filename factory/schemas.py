"""Pydantic models exchanged between agents."""

import re

from pydantic import BaseModel, Field, field_validator, model_validator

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
    # the feature's Fixed contract (exact names); set by the orchestrator from the feature, never trusted from the model
    contract: list[str] = []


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
    holdout_files: list[TestFile] = []


class Feature(BaseModel):
    id: str = Field(pattern=r"^f\d+$")
    title: str = Field(max_length=60)
    description: str
    acceptance_criteria: list[str] = Field(min_length=1)
    contract: list[str] = []
    depends_on: list[str] = []


class Question(BaseModel):
    id: str
    question: str
    default_assumption: str
    blocking: bool = False


class ManagerPlan(BaseModel):
    summary: str
    features: list[Feature] = Field(min_length=1, max_length=8)
    questions: list[Question] = Field(default_factory=list, max_length=5)
    assumptions: list[str] = []

    @model_validator(mode="after")
    def _check_structure(self) -> "ManagerPlan":
        feature_ids = [f.id for f in self.features]
        if len(feature_ids) != len(set(feature_ids)):
            raise ValueError("feature ids must be unique")
        question_ids = [q.id for q in self.questions]
        if len(question_ids) != len(set(question_ids)):
            raise ValueError("question ids must be unique")
        seen: set[str] = set()
        for feature in self.features:
            unknown = [d for d in feature.depends_on if d not in seen]
            if unknown:
                raise ValueError(
                    f"feature {feature.id} depends_on must name earlier features only: {unknown}"
                )
            seen.add(feature.id)
        return self
