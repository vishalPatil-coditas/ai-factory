import json

from factory.events import RunLog
from factory.questions import (
    ANSWERS_FILE,
    QUESTIONS_FILE,
    post_questions,
    read_answers,
    save_answers,
    wait_for_answers,
)
from factory.schemas import Question


class Clock:
    """Fake monotonic clock: sleep() advances time and can run a hook."""

    def __init__(self, on_sleep=None):
        self.t = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps += 1
        self.t += s
        if self.on_sleep:
            self.on_sleep(self.sleeps)


def _qs():
    return [
        Question(id="q1", question="Which db?", default_assumption="sqlite", blocking=True),
        Question(id="q2", question="Theme?", default_assumption="light"),
    ]


def _log(tmp_path):
    return RunLog(tmp_path / "events.jsonl")


def test_no_blocking_returns_immediately_with_defaults(tmp_path):
    clock = Clock()
    qs = [Question(id="q1", question="x", default_assumption="d1")]
    res = wait_for_answers(tmp_path, qs, 300, _log(tmp_path), now=clock.now, sleep=clock.sleep)
    assert clock.sleeps == 0
    assert res.answers == {"q1": "d1"}
    assert res.answered == []
    assert res.defaulted == ["q1"]


def test_waits_until_blocking_answered(tmp_path):
    def on_sleep(n):
        if n == 3:
            (tmp_path / ANSWERS_FILE).write_text(json.dumps({"q1": "postgres"}), encoding="utf-8")

    clock = Clock(on_sleep)
    # sleep #3 writes the file; the poll after it sees the answer
    res = wait_for_answers(tmp_path, _qs(), 300, _log(tmp_path), poll_s=2.0, now=clock.now, sleep=clock.sleep)
    assert clock.sleeps == 3
    assert res.answered == ["q1"]
    assert res.defaulted == ["q2"]
    assert res.answers == {"q1": "postgres", "q2": "light"}


def test_timeout_uses_defaults(tmp_path):
    clock = Clock()
    res = wait_for_answers(tmp_path, _qs(), 10, _log(tmp_path), poll_s=2.0, now=clock.now, sleep=clock.sleep)
    assert clock.t >= 10
    assert res.answered == []
    assert res.defaulted == ["q1", "q2"]
    assert res.answers == {"q1": "sqlite", "q2": "light"}


def test_non_blocking_answer_is_picked_up_at_return(tmp_path):
    post_questions(tmp_path, _qs(), _log(tmp_path))
    save_answers(tmp_path, {"q1": "mysql", "q2": "dark"})
    clock = Clock()
    res = wait_for_answers(tmp_path, _qs(), 300, _log(tmp_path), now=clock.now, sleep=clock.sleep)
    assert clock.sleeps == 0
    assert res.answered == ["q1", "q2"]
    assert res.answers == {"q1": "mysql", "q2": "dark"}


def test_save_answers_merges_and_ignores_unknown_and_blank(tmp_path):
    post_questions(tmp_path, _qs(), _log(tmp_path))
    save_answers(tmp_path, {"q1": "pg", "zzz": "nope", "q2": "   "})
    assert read_answers(tmp_path) == {"q1": "pg"}
    save_answers(tmp_path, {"q2": "dark", "q1": ""})
    assert read_answers(tmp_path) == {"q1": "pg", "q2": "dark"}


def test_post_questions_writes_file(tmp_path):
    post_questions(tmp_path, _qs(), _log(tmp_path))
    data = json.loads((tmp_path / QUESTIONS_FILE).read_text(encoding="utf-8"))
    assert [d["id"] for d in data] == ["q1", "q2"]
    assert data[0]["blocking"] is True
    assert data[0]["default_assumption"] == "sqlite"
    assert isinstance(data[0]["asked_ts"], float)


def test_events_logged(tmp_path):
    log = _log(tmp_path)
    clock = Clock(lambda n: (tmp_path / ANSWERS_FILE).write_text('{"q1": "a"}', encoding="utf-8"))
    wait_for_answers(tmp_path, _qs(), 60, log, now=clock.now, sleep=clock.sleep)
    events = log.read()
    wait = next(e for e in events if e["kind"] == "questions_wait")
    done = next(e for e in events if e["kind"] == "questions_done")
    assert wait["agent"] == "manager" and done["agent"] == "manager"
    assert wait["ids"] == ["q1"]
    assert wait["timeout_s"] == 60
    assert wait["deadline_ts"] > 1_000_000_000  # wall-clock epoch
    assert done["answered"] == ["q1"]
    assert done["defaulted"] == ["q2"]


def test_corrupt_answers_file_treated_as_empty(tmp_path):
    (tmp_path / ANSWERS_FILE).write_text("{not json", encoding="utf-8")
    assert read_answers(tmp_path) == {}
    (tmp_path / ANSWERS_FILE).write_text("[1, 2]", encoding="utf-8")
    assert read_answers(tmp_path) == {}
    clock = Clock()
    res = wait_for_answers(tmp_path, _qs(), 4, _log(tmp_path), poll_s=2.0, now=clock.now, sleep=clock.sleep)
    assert res.defaulted == ["q1", "q2"]
