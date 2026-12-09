import pytest
from pydantic import ValidationError

from factory.schemas import Plan, ReviewResult, Task, TestFile, TestFiles


def _plan(files: list[str], tasks=None) -> Plan:
    return Plan(
        summary="s",
        acceptance_criteria=["c"],
        tasks=tasks if tasks is not None else [Task(id="t1", description="d", files=files)],
        test_plan=["t"],
        assumptions=[],
    )


@pytest.mark.parametrize(
    "bad", ["../x.py", "a/../../x.py", "C:/x.py", "C:\\x.py", "/etc/x", "\\etc\\x"]
)
def test_plan_rejects_escaping_paths(bad):
    with pytest.raises(ValidationError):
        _plan([bad])


def test_plan_requires_tasks():
    with pytest.raises(ValidationError):
        _plan([], tasks=[])


def test_plan_max_six_tasks():
    tasks = [Task(id=f"t{i}", description="d", files=["a.py"]) for i in range(7)]
    with pytest.raises(ValidationError):
        _plan([], tasks=tasks)


def test_plan_requires_acceptance_criteria():
    with pytest.raises(ValidationError):
        Plan(
            summary="s",
            acceptance_criteria=[],
            tasks=[Task(id="t", description="d", files=[])],
            test_plan=[],
            assumptions=[],
        )


def test_plan_normalises_backslashes():
    plan = _plan(["tinydb\\table.py"])
    assert plan.tasks[0].files == ["tinydb/table.py"]


def test_review_result_and_test_files():
    assert ReviewResult(approved=True, required_changes=[]).approved
    with pytest.raises(ValidationError):
        TestFiles(files=[])
    assert TestFiles(files=[TestFile(path="tests/test_a.py", content="x")]).files[0].path
