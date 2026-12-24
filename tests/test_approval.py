"""The approval channel (factory/approval.py): the run posts a plan, a person decides, the run picks the decision up."""

import json

import pytest

from factory.approval import (
    close_request,
    post_request,
    read_request,
    save_decision,
    wait_for_decision,
)
from factory.events import RunLog
from factory.spec import spec_digest

SPEC = "# Plan for approval: r1\n\n## Goal\n\nBuild a shop\n\n## Approval\n\nWaiting\n"
NEWER = SPEC.replace("a shop", "a bigger shop")


@pytest.fixture
def log(tmp_path):
    return RunLog(tmp_path / "events.jsonl")


class Clock:
    """A clock that only moves when the code sleeps; `at` maps a time to something a person does then."""

    def __init__(self, at=None):
        self.t, self.at = 0.0, dict(at or {})

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        for due in [d for d in self.at if d <= self.t]:
            self.at.pop(due)()


def kinds(log):
    return [e["kind"] for e in log.read()]


def test_posting_a_plan_writes_the_page_and_opens_the_request(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    assert digest == spec_digest(SPEC)
    assert (tmp_path / "spec.md").read_text(encoding="utf-8") == SPEC
    request = read_request(tmp_path)
    assert (request["digest"], request["round"], request["state"]) == (digest, 1, "open")
    assert request["spec"] == SPEC and request["decision"] is None
    [event] = log.read()
    assert (event["kind"], event["digest"], event["round"]) == ("approval_requested", digest, 1)


def test_no_request_reads_as_none(tmp_path):
    assert read_request(tmp_path) is None
    (tmp_path / "approval.json").write_text("{half", encoding="utf-8")
    assert read_request(tmp_path) is None


def test_an_approval_ends_the_wait_with_who_gave_it(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    clock = Clock({4: lambda: save_decision(tmp_path, digest, "approve", by="Asha")})
    decision = wait_for_decision(tmp_path, digest, 60, log, now=clock.now, sleep=clock.sleep)
    assert (decision.action, decision.by, clock.t) == ("approve", "Asha", 4)
    wait, end = [e for e in log.read() if e["kind"] in ("approval_wait", "approval_done")]
    assert wait["timeout_s"] == 60 and wait["deadline_ts"] > wait["ts"]
    assert (end["action"], end["by"], end["digest"]) == ("approve", "Asha", digest)


def test_a_change_request_carries_its_note(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    save_decision(tmp_path, digest, "change", note=" no guest checkout ", by="Asha")
    decision = wait_for_decision(tmp_path, digest, 0, log)
    assert (decision.action, decision.note) == ("change", "no guest checkout")


def test_nobody_answers_in_time(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    clock = Clock()
    decision = wait_for_decision(tmp_path, digest, 10, log, now=clock.now, sleep=clock.sleep)
    assert decision.action == "none" and clock.t == 10
    assert read_request(tmp_path)["state"] == "open"  # a person can still approve, then resume


def test_an_approval_given_after_the_run_stopped_counts_when_the_same_plan_is_posted_again(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    assert wait_for_decision(tmp_path, digest, 0, log).action == "none"
    save_decision(tmp_path, digest, "approve")
    assert read_request(tmp_path)["decision"]["action"] == "approve"
    assert post_request(tmp_path, SPEC, 1, log) == digest
    assert wait_for_decision(tmp_path, digest, 0, log).action == "approve"


def test_stale_approval_is_refused(tmp_path, log):
    old = post_request(tmp_path, SPEC, 1, log)
    new = post_request(tmp_path, NEWER, 2, log)
    with pytest.raises(ValueError, match="changed"):
        save_decision(tmp_path, old, "approve")
    assert wait_for_decision(tmp_path, new, 0, log).action == "none"


def test_a_decision_for_the_plan_before_does_not_approve_the_new_one(tmp_path, log):
    old = post_request(tmp_path, SPEC, 1, log)
    save_decision(tmp_path, old, "approve")
    new = post_request(tmp_path, NEWER, 2, log)
    assert wait_for_decision(tmp_path, new, 0, log).action == "none"


def test_a_used_decision_does_not_answer_the_same_plan_twice(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    save_decision(tmp_path, digest, "change", note="smaller")
    assert wait_for_decision(tmp_path, digest, 0, log).action == "change"
    close_request(tmp_path, "change")
    assert post_request(tmp_path, SPEC, 2, log) == digest  # the Manager came back with the same plan
    assert wait_for_decision(tmp_path, digest, 0, log).action == "none"


def test_a_closed_request_takes_no_more_decisions(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    close_request(tmp_path, "approve")
    assert read_request(tmp_path)["state"] == "approve"
    with pytest.raises(ValueError, match="no plan"):
        save_decision(tmp_path, digest, "approve")


@pytest.mark.parametrize("action, note, match", [
    ("change", "  ", "what to change"), ("none", "", "approve or change"), ("merge", "", "approve or change"),
    ("change", "x" * 20_001, "longer than")])
def test_a_bad_decision_is_refused(tmp_path, log, action, note, match):
    digest = post_request(tmp_path, SPEC, 1, log)
    with pytest.raises(ValueError, match=match):
        save_decision(tmp_path, digest, action, note=note)
    assert read_request(tmp_path)["decision"] is None


def test_deciding_without_a_request_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no plan"):
        save_decision(tmp_path, "x", "approve")


def test_a_half_written_decision_counts_as_none(tmp_path, log):
    digest = post_request(tmp_path, SPEC, 1, log)
    (tmp_path / "approval-decision.json").write_text("{half", encoding="utf-8")
    assert wait_for_decision(tmp_path, digest, 0, log).action == "none"
    (tmp_path / "approval-decision.json").write_text(json.dumps({"digest": digest, "action": "yes"}), encoding="utf-8")
    assert wait_for_decision(tmp_path, digest, 0, log).action == "none"
