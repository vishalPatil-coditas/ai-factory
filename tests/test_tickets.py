"""Failed CI checks / deploy -> a GitHub issue plus a change request; scrubbed, capped, never twice."""

import json

from factory import runner, ship
from factory.changes import list_changes, pending_changes
from factory.secrets import redact
from factory.tickets import TICKETS_FILE, ticket_failure
from tests.test_ship import DONE, FakeGh, check, happy_fake, js, kinds, make, out, run_input

ISSUE = "https://github.com/acme/shop/issues/5"
LOG = ("build\tRun npm test\tFAIL src/cart.test.ts\n  expected 3, got 2\n"
       "GROQ_API_KEY=gsk_abcdefghijklmnopqrstuvwxyz123456 token: ghp_" + "a" * 36 + "\n")


def failing_fake() -> FakeGh:
    fake = happy_fake([check("ci", "fail"), check("lint", "pass")])
    fake.on(("run", "list"), js([{"databaseId": 9, "name": "CI", "conclusion": "failure", "headSha": "pushedsha"},
                                 {"databaseId": 8, "name": "old", "conclusion": "failure", "headSha": "older"}]))
    fake.on(("run", "view"), out(LOG))
    fake.on(("issue", "create"), out(ISSUE + "\n"))
    return fake


def _sub(tmp_path, name):
    path = tmp_path / name
    path.mkdir(exist_ok=True)
    return path


def events_of(inp, kind):
    return [e for e in inp.log.read() if e["kind"] == kind]


def test_redact_hides_keys_tokens_and_assigned_values():
    text = redact("GROQ_API_KEY=gsk_abcdefghijklmnopqrstuvwxyz123456\nAuthorization: Bearer abcdefghijklmnopqrstuv\n"
                  "password = 'hunter2hunter2'\n-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----\n")
    assert "gsk_" not in text and "abcdefghijklmnopqrstuv" not in text and "hunter2" not in text and "MIIE" not in text
    assert text.count("[redacted]") >= 4


def test_failed_checks_open_an_issue_and_queue_a_change_request(tmp_path):
    inp = run_input(tmp_path, merge=True)
    fake = failing_fake()
    gh, _ = make(fake)
    ship.deliver(inp, gh)

    [ticket] = events_of(inp, "ticket")
    assert ticket["ok"] is True and ticket["failure"] == "checks" and ticket["names"] == ["ci"]
    assert ticket["issue"] == ISSUE and ticket["change"]
    create = fake.ran("issue", "create")[0]
    assert create[create.index("--title") + 1] == "factory: CI checks failed: ci"
    body = (inp.run_dir / create[create.index("--body-file") + 1].split("/")[-1]).read_text(encoding="utf-8")
    assert "expected 3, got 2" in body and "pull request #12" in body and "--- CI ---" in body
    assert "gsk_" not in body and "ghp_" not in body
    assert fake.ran("run", "view")[0][2] == "9"  # only the failed run of the pushed commit
    [change] = pending_changes(inp.run_dir)
    assert change.read_text(encoding="utf-8").strip() == body.strip()
    assert list_changes(inp.run_dir)[0]["first_line"].startswith("## CI checks failed")


def test_the_same_failure_is_never_ticketed_twice_and_the_cap_holds(tmp_path):
    inp = run_input(tmp_path, merge=True, tickets_max=2)
    gh, _ = make(failing_fake())
    ship.deliver(inp, gh)
    ship.deliver(inp, gh)  # e.g. a resume that ends with the same red check
    assert len(events_of(inp, "ticket")) == 1
    assert "already ticketed" in events_of(inp, "ticket_skipped")[0]["reason"]

    fake = failing_fake().on(("pr", "checks"), js([check("e2e", "fail")]))
    ship.deliver(inp, make(fake)[0])
    fake = failing_fake().on(("pr", "checks"), js([check("unit", "fail")]))
    ship.deliver(inp, make(fake)[0])
    assert len(events_of(inp, "ticket")) == 2 and "tickets_max = 2" in events_of(inp, "ticket_skipped")[-1]["reason"]
    assert len(json.loads((inp.run_dir / TICKETS_FILE).read_text(encoding="utf-8"))) == 2
    assert fake.ran("issue", "create") == []


def test_failed_deploy_is_ticketed_with_its_run_log(tmp_path):
    inp = run_input(tmp_path, merge=True, deploy=True, deploy_workflow="deploy.yml")
    fake = happy_fake()
    failed = {**DONE, "conclusion": "failure", "event": "push"}
    fake.on(("run", "list"), js([failed]))
    fake.on(("run", "view"), out("smoke test: GET /health returned 500"))
    fake.on(("issue", "create"), out(ISSUE))
    ship.deliver(inp, make(fake)[0])
    [ticket] = events_of(inp, "ticket")
    assert ticket["failure"] == "deploy" and ticket["names"] == ["deploy.yml"]
    assert ["run", "view", "77", "--repo", "acme/shop", "--log-failed"] in fake.calls
    body = pending_changes(inp.run_dir)[0].read_text(encoding="utf-8")
    assert "GET /health returned 500" in body and DONE["url"] in body


def test_no_ticket_when_switched_off_or_checks_pass(tmp_path):
    inp = run_input(tmp_path, merge=True, tickets=False)
    ship.deliver(inp, make(failing_fake())[0])
    assert not events_of(inp, "ticket") and not pending_changes(inp.run_dir)
    inp = run_input(_sub(tmp_path, "b"), merge=True)
    ship.deliver(inp, make(happy_fake())[0])
    assert not events_of(inp, "ticket")


def test_without_merge_checks_are_watched_only_when_asked(tmp_path):
    inp = run_input(tmp_path)
    fake = failing_fake()
    ship.deliver(inp, make(fake)[0])
    assert fake.ran("pr", "checks") == [] and not events_of(inp, "ticket")
    inp = run_input(_sub(tmp_path, "b"), tickets_wait_checks=True)
    ship.deliver(inp, make(failing_fake())[0])
    assert kinds(inp)["pr_checks"]["result"] == "failed" and events_of(inp, "ticket")[0]["ok"] is True


def test_issue_failure_still_queues_the_change_and_nothing_raises(tmp_path):
    inp = run_input(tmp_path, merge=True)
    fake = failing_fake().on(("issue", "create"), out("HTTP 403: Resource not accessible", 1))
    ship.deliver(inp, make(fake)[0])
    [ticket] = events_of(inp, "ticket")
    assert ticket["ok"] is False and "403" in ticket["issue_error"] and ticket["change"]
    assert len(pending_changes(inp.run_dir)) == 1

    inp = run_input(_sub(tmp_path, "c"), merge=True)
    out_ = ticket_failure(inp, None, "acme/shop", "checks", ["ci"])  # a broken gh: logged, never raised
    assert "error" in out_ and events_of(inp, "ticket")[0]["ok"] is False


def test_report_lists_the_tickets():
    events = [{"kind": "ticket", "ts": 0, "names": ["ci"], "issue": ISSUE, "change": "cr-1", "ok": True},
              {"kind": "ticket_skipped", "names": ["ci"], "reason": "this failure was already ticketed"}]
    text = "\n".join(runner._tickets_section(events))
    assert "## Auto-tickets" in text and ISSUE in text and "cr-1" in text and "already ticketed" in text
