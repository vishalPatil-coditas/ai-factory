"""Questions channel: the Manager asks the operator once, then proceeds with defaults."""

import json
import time
from dataclasses import dataclass
from pathlib import Path

from factory.events import RunLog
from factory.fsutil import write_atomic
from factory.schemas import Question

QUESTIONS_FILE = "questions.json"  # [{"id","question","default_assumption","blocking","asked_ts"}]
ANSWERS_FILE = "answers.json"  # {"q1": "text", ...}


@dataclass
class AnswerSet:
    answers: dict[str, str]  # every question id -> final text (answer or default)
    answered: list[str]  # ids answered by a person
    defaulted: list[str]  # ids that fell back to default_assumption


def post_questions(run_dir: Path, questions: list[Question], log: RunLog) -> None:
    """Write the questions where the control screen reads them."""
    asked_ts = time.time()
    rows = [{**q.model_dump(), "asked_ts": asked_ts} for q in questions]
    write_atomic(Path(run_dir) / QUESTIONS_FILE, json.dumps(rows, indent=2))
    log.log("manager", "questions_posted", ids=[q.id for q in questions])


def read_answers(run_dir: Path) -> dict[str, str]:
    """Answers given so far; a missing, half-written or malformed file counts as no answers."""
    try:
        data = json.loads((Path(run_dir) / ANSWERS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def save_answers(run_dir: Path, answers: dict[str, str]) -> None:
    """Merge `answers` into the answers file; unknown question ids and blank text are ignored."""
    run_dir = Path(run_dir)
    try:
        rows = json.loads((run_dir / QUESTIONS_FILE).read_text(encoding="utf-8"))
        known = {r["id"] for r in rows}
    except (OSError, ValueError, TypeError, KeyError):
        known = set()
    merged = read_answers(run_dir)
    for qid, text in answers.items():
        if qid in known and isinstance(text, str) and text.strip():
            merged[qid] = text.strip()
    write_atomic(run_dir / ANSWERS_FILE, json.dumps(merged, indent=2))


def wait_for_answers(
    run_dir: Path,
    questions: list[Question],
    timeout_s: int,
    log: RunLog,
    poll_s: float = 2.0,
    now=time.monotonic,
    sleep=time.sleep,
) -> AnswerSet:
    """Wait (bounded) until every blocking question is answered, then merge answers with defaults."""
    blocking = [q.id for q in questions if q.blocking]

    def given() -> dict[str, str]:
        return {k: v for k, v in read_answers(run_dir).items() if v.strip()}

    if blocking:
        log.log("manager", "questions_wait", ids=blocking, timeout_s=timeout_s,
                deadline_ts=time.time() + timeout_s)
        deadline = now() + timeout_s
        while not all(i in given() for i in blocking) and now() < deadline:
            sleep(poll_s)

    got = given()
    result = AnswerSet(answers={}, answered=[], defaulted=[])
    for q in questions:
        if q.id in got:
            result.answers[q.id] = got[q.id]
            result.answered.append(q.id)
        else:
            result.answers[q.id] = q.default_assumption
            result.defaulted.append(q.id)
    log.log("manager", "questions_done", answered=result.answered, defaulted=result.defaulted)
    return result
