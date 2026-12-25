"""factory/ship.py: the GitHub delivery steps, against a scripted fake `gh` and a fake clock (no network, no waiting)."""

import json
from pathlib import Path

import pytest

from factory import ship
from factory.config import Settings
from factory.events import RunLog
from factory.proc import ProcessOutcome
from factory.ship import Gh, ShipInput
from factory.state import FeatureState
from factory.verifier import BuildResult

REPO = "acme/shop"


def out(text: str = "", code: int = 0) -> ProcessOutcome:
    return ProcessOutcome(returncode=code, output=text, timed_out=False)


def js(value, code: int = 0) -> ProcessOutcome:
    return out(json.dumps(value), code)


class FakeGh:
    """Answers gh calls by argument prefix. A reply is an outcome, an exception, or a list of them used in order
    (the last one repeats). An unscripted call fails the test."""

    def __init__(self, *rules):
        self.rules: list[tuple[tuple[str, ...], list]] = []
        for prefix, reply in rules:
            self.on(prefix, reply)
        self.calls: list[list[str]] = []

    def on(self, prefix: tuple[str, ...], reply) -> "FakeGh":
        self.rules.insert(0, (prefix, list(reply) if isinstance(reply, list) else [reply]))
        return self

    def __call__(self, args: list[str], timeout: float) -> ProcessOutcome:
        self.calls.append(list(args))
        for prefix, replies in self.rules:
            if tuple(args[: len(prefix)]) == prefix:
                reply = replies.pop(0) if len(replies) > 1 else replies[0]
                if isinstance(reply, BaseException):
                    raise reply
                return reply
        raise AssertionError(f"unscripted gh call: {args}")

    def ran(self, *prefix: str) -> list[list[str]]:
        return [c for c in self.calls if tuple(c[: len(prefix)]) == prefix]


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def wall(self) -> float:
        return 1_800_000_000 + self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make(fake: FakeGh) -> tuple[Gh, Clock]:
    clock = Clock()
    return Gh(fake, sleep=clock.sleep, now=clock.now, wall=clock.wall), clock


def iso(clock: Clock, offset: float = 0) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(clock.wall() + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- github_repo / title / merge gates ----

@pytest.mark.parametrize("url, expected", [
    ("https://github.com/acme/shop", "acme/shop"),
    ("https://github.com/acme/shop.git", "acme/shop"),
    ("https://github.com/acme/shop/", "acme/shop"),
    ("https://bob:ghp_secret@github.com/acme/shop.git", "acme/shop"),
    ("https://x-access-token@github.com/acme/my.repo-2.git", "acme/my.repo-2"),
    ("ssh://git@github.com/acme/shop.git", "acme/shop"),
    ("git@github.com:acme/shop.git", "acme/shop"),
    ("git@github.com:acme/shop", "acme/shop"),
    ("https://gitlab.com/acme/shop", None),
    ("git@gitlab.com:acme/shop.git", None),
    ("http://github.com/acme/shop", None),
    ("https://github.com/acme", None),
    ("https://github.com/acme/shop/tree/main", None),
    ("C:/work/shop", None),
    ("", None),
    (None, None),
])
def test_github_repo_url_forms(url, expected):
    assert ship.github_repo(url) == expected


def test_pr_title_uses_the_first_line_of_the_problem():
    assert ship.pr_title("\n\n## Build a cart  \nmore", "r1") == "factory: Build a cart"
    assert ship.pr_title("   \n", "r1") == "factory: r1"
    long = ship.pr_title("x" * 300, "r1")
    assert len(long) <= 70 and long.startswith("factory: xxx")


def feature(fid="f1", status="done", approved=True, title="Feature") -> FeatureState:
    return FeatureState(id=fid, title=title, status=status, reviewer_approved=approved)


GREEN = BuildResult("passed", ["npm", "run", "build"], "")


def test_merge_blockers_open_when_everything_is_clean():
    assert ship.merge_blockers("full_green", [feature(), feature("f2")], GREEN, []) == []
    assert ship.merge_blockers("full_green", [feature()], None, []) == []
    assert ship.merge_blockers("full_green", [feature()], BuildResult("not_checked", [], ""), []) == []


def test_merge_blockers_each_reason():
    assert "partial" in ship.merge_blockers("partial", [feature()], GREEN, [])[0]
    unapproved = ship.merge_blockers("full_green", [feature(), feature("f2", approved=None), feature("f3", approved=False)],
                                     GREEN, [])
    assert len(unapproved) == 1 and "f2, f3" in unapproved[0] and "f1" not in unapproved[0]
    assert "build" in ship.merge_blockers("full_green", [feature()], BuildResult("failed", ["x"], "boom"), [])[0]
    assert "standards" in ship.merge_blockers("full_green", [feature()], GREEN, [{"kind": "standards_waived"}])[0]
    assert "secrets" in ship.merge_blockers("full_green", [feature()], GREEN, [{"kind": "secrets_found"}])[0]
    everything = ship.merge_blockers("partial", [feature(approved=False)], BuildResult("failed", [], ""),
                                     [{"kind": "standards_waived"}, {"kind": "secrets_found"}])
    assert len(everything) == 5


# ---- gh plumbing ----

def test_gh_not_installed_is_a_clear_failure_not_an_exception():
    gh, _ = make(FakeGh(((), FileNotFoundError("gh"))))
    result = ship.choose_base(gh, REPO, "", None)
    assert result.ok is False and "gh CLI not installed" in result.error
    assert ship.post_review(gh, REPO, 1, Path("x")).error == "gh CLI not installed"
    assert ship.merge_pr(gh, REPO, 1, "abc").reason == "gh CLI not installed"
    assert ship.wait_for_checks(gh, REPO, 1, 60).result == "error"
    assert ship.run_deploy(gh, REPO, "main", "abc", "", 60).reason == "gh CLI not installed"


def test_default_runner_passes_the_environment_and_never_prompts(monkeypatch):
    seen = {}

    def fake_run(cmd, env, timeout):
        seen.update(cmd=cmd, env=env, timeout=timeout)
        return out("ok")

    monkeypatch.setattr(ship, "run_with_timeout", fake_run)
    monkeypatch.setenv("GH_TOKEN", "tok-123")
    monkeypatch.setenv("SOME_API_KEY", "k")
    ship.default_runner(["pr", "list"], 5)
    assert seen["cmd"] == ["gh", "pr", "list"] and seen["timeout"] == 5
    assert seen["env"]["GH_TOKEN"] == "tok-123" and seen["env"]["SOME_API_KEY"] == "k"  # gh is trusted: not scrubbed
    assert seen["env"]["GH_PROMPT_DISABLED"] == "1" and seen["env"]["NO_COLOR"] == "1"
    assert seen["env"]["GH_NO_UPDATE_NOTIFIER"] == "1"


def test_errors_are_redacted_capped_and_never_raised():
    leaky = "fatal: https://bob:s3cret@github.com/acme/shop.git denied " + "x" * 800
    gh, _ = make(FakeGh((("pr", "review"), out(leaky, 1))))
    result = ship.post_review(gh, REPO, 3, Path("r.md"))
    assert result.ok is False and "s3cret" not in result.error and "bob" not in result.error
    assert len(result.error) <= 500
    boom, _ = make(FakeGh((("pr", "review"), RuntimeError("kaput https://u:pw@github.com/a/b"))))
    result = ship.post_review(boom, REPO, 3, Path("r.md"))
    assert result.ok is False and "kaput" in result.error and "pw@" not in result.error


# ---- base branch ----

def test_base_is_pr_base_when_set():
    fake = FakeGh()
    gh, _ = make(fake)
    assert ship.choose_base(gh, REPO, " release ", "main") == ship.BaseResult(True, "release")
    assert fake.calls == []


def test_base_is_the_ref_when_it_is_a_remote_branch():
    fake = FakeGh((("api",), out("{}")))
    gh, _ = make(fake)
    assert ship.choose_base(gh, REPO, "", "develop").branch == "develop"
    assert fake.calls == [["api", "repos/acme/shop/branches/develop"]]


def test_base_with_a_slash_in_the_branch_name():
    fake = FakeGh((("api",), out("{}")))
    gh, _ = make(fake)
    assert ship.choose_base(gh, REPO, "", "feature/x").branch == "feature/x"
    assert fake.calls[0][1] == "repos/acme/shop/branches/feature/x"


def test_base_falls_back_to_the_default_branch_for_a_tag_or_sha_or_no_ref():
    for ref in ("v1.2.0", None, ""):
        fake = FakeGh((("api",), out("Not Found", 1)), (("repo", "view"), out("main\n")))
        gh, _ = make(fake)
        assert ship.choose_base(gh, REPO, "", ref).branch == "main"
        assert fake.ran("repo", "view")[0] == ["repo", "view", REPO, "--json", "defaultBranchRef",
                                                "--jq", ".defaultBranchRef.name"]
        assert len(fake.ran("api")) == (1 if ref else 0)


def test_base_failure_is_reported():
    gh, _ = make(FakeGh((("repo", "view"), out("HTTP 404", 1))))
    result = ship.choose_base(gh, REPO, "", None)
    assert result.ok is False and "404" in result.error


# ---- open or update the PR ----

BRANCH = "factory/r1"


def test_pr_is_created_with_a_body_file_and_draft_flag(tmp_path):
    body = tmp_path / "pr-body.md"
    fake = FakeGh((("pr", "list"), js([])), (("pr", "create"), out("Creating...\nhttps://github.com/acme/shop/pull/42\n")))
    gh, _ = make(fake)
    pr = ship.open_pr(gh, REPO, BRANCH, "main", "factory: t", body, draft=True)
    assert (pr.ok, pr.action, pr.number, pr.url, pr.draft, pr.base) == (
        True, "created", 42, "https://github.com/acme/shop/pull/42", True, "main")
    assert fake.ran("pr", "list")[0] == ["pr", "list", "--repo", REPO, "--head", BRANCH, "--state", "open",
                                          "--json", "number,url,isDraft"]
    create = fake.ran("pr", "create")[0]
    assert create == ["pr", "create", "--repo", REPO, "--head", BRANCH, "--base", "main", "--title", "factory: t",
                      "--body-file", str(body), "--draft"]
    assert "--body" not in create


def test_pr_not_draft_has_no_draft_flag(tmp_path):
    fake = FakeGh((("pr", "list"), js([])), (("pr", "create"), out("https://github.com/acme/shop/pull/7")))
    gh, _ = make(fake)
    pr = ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b.md", draft=False)
    assert pr.number == 7 and pr.draft is False and "--draft" not in fake.ran("pr", "create")[0]


def test_pr_create_failure_and_unreadable_url(tmp_path):
    gh, _ = make(FakeGh((("pr", "list"), js([])), (("pr", "create"), out("HTTP 422: nothing to compare", 1))))
    assert "nothing to compare" in ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b", False).error
    gh, _ = make(FakeGh((("pr", "list"), js([])), (("pr", "create"), out("done"))))
    result = ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b", False)
    assert result.ok is False and "PR url" in result.error
    gh, _ = make(FakeGh((("pr", "list"), out("HTTP 401", 1))))
    assert "401" in ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b", False).error


@pytest.mark.parametrize("was_draft, want_draft, ready_args", [
    (False, True, ["pr", "ready", "9", "--repo", REPO, "--undo"]),
    (True, False, ["pr", "ready", "9", "--repo", REPO]),
    (True, True, None),
    (False, False, None),
])
def test_existing_pr_is_edited_and_its_draft_state_made_to_match(tmp_path, was_draft, want_draft, ready_args):
    body = tmp_path / "pr-body.md"
    url = "https://github.com/acme/shop/pull/9"
    fake = FakeGh((("pr", "list"), js([{"number": 9, "url": url, "isDraft": was_draft}])),
                  (("pr", "edit"), out()), (("pr", "ready"), out()))
    gh, _ = make(fake)
    pr = ship.open_pr(gh, REPO, BRANCH, "main", "factory: t", body, draft=want_draft)
    assert (pr.ok, pr.action, pr.number, pr.url, pr.draft) == (True, "updated", 9, url, want_draft)
    assert fake.ran("pr", "edit") == [["pr", "edit", "9", "--repo", REPO, "--title", "factory: t",
                                       "--body-file", str(body)]]
    assert fake.ran("pr", "ready") == ([ready_args] if ready_args else [])
    assert fake.ran("pr", "create") == []


def test_existing_pr_edit_failure_and_ready_failure(tmp_path):
    base = (("pr", "list"), js([{"number": 9, "url": "u", "isDraft": False}]))
    gh, _ = make(FakeGh(base, (("pr", "edit"), out("HTTP 403", 1))))
    result = ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b", False)
    assert result.ok is False and result.number == 9 and "403" in result.error
    gh, _ = make(FakeGh(base, (("pr", "edit"), out()), (("pr", "ready"), out("cannot", 1))))
    result = ship.open_pr(gh, REPO, BRANCH, "main", "t", tmp_path / "b", True)
    assert result.ok is True and result.draft is False and "cannot" in result.error  # the PR is updated; draft unchanged


# ---- review comment ----

def test_review_comment_is_a_comment_review_from_a_file():
    fake = FakeGh((("pr", "review"), out()))
    gh, _ = make(fake)
    assert ship.post_review(gh, REPO, 5, Path("rev.md")).ok is True
    assert fake.calls == [["pr", "review", "5", "--repo", REPO, "--comment", "--body-file", "rev.md"]]


def test_review_body_lists_features_changes_standards_and_build():
    events = [
        {"kind": "review", "feature": "f1", "approved": False, "required_changes": ["add a docstring"]},
        {"kind": "review", "feature": "f1", "approved": True, "required_changes": []},
        {"kind": "review", "feature": "f2", "required_changes": ["older change"]},
        {"kind": "review_capped", "feature": "f2", "required_changes": ["rename x", "handle None"]},
        {"kind": "standards_found", "feature": "f2", "hits": ["a.tsx:3 (potato)"]},
        {"kind": "standards_waived", "feature": "f2", "hits": ["b.tsx:9 (sunset)"]},
        {"kind": "standards_found", "feature": "f1", "hits": ["not-in-f2"]},
    ]
    features = [feature("f1", title="Add cart"), feature("f2", "partial", False, "Checkout"), feature("f3", approved=None)]
    body = ship.review_body(features, BuildResult("failed", ["npm", "run", "build"], "boom"), events)
    assert body.startswith("## Factory review")
    assert "### f1: Add cart" in body and "Reviewer: approved" in body
    f2 = body[body.index("### f2"):body.index("### f3")]
    assert "Status: partial" in f2 and "Reviewer: not approved" in f2
    assert "rename x" in f2 and "handle None" in f2 and "older change" not in f2  # the last review only
    assert "a.tsx:3 (potato)" in f2 and "b.tsx:9 (sunset)" in f2 and "not-in-f2" not in f2
    f1 = body[body.index("### f1"):body.index("### f2")]
    assert "add a docstring" not in f1  # the last f1 review had no changes left
    assert "Reviewer: n/a" in body[body.index("### f3"):]
    assert body.rstrip().endswith("Build: failed (npm run build)")



def test_review_body_gives_the_reason_for_a_skip():
    skipped = FeatureState(id="f2", title="Checkout", status="skipped", summary="needs f1, which failed")
    assert "- Status: skipped (needs f1, which failed)" in ship.review_body([skipped], None, [])


def test_review_body_lists_the_reviewer_points_the_gate_dropped():
    events = [
        {"kind": "review_uncited_dropped", "feature": "f1", "dropped": ["add more comments"], "kept": []},
        {"kind": "review", "feature": "f1", "approved": True, "required_changes": []},
    ]
    body = ship.review_body([feature("f1", title="Add cart")], None, events)
    assert "Reviewer: approved" in body
    assert "Reviewer points dropped" in body and "add more comments" in body


# ---- checks polling ----

def check(name, bucket, state="SUCCESS"):
    return {"name": name, "state": state, "bucket": bucket}


def test_checks_pending_then_pass():
    pending = js([check("ci", "pending", "IN_PROGRESS"), check("lint", "pass")], 8)  # gh exits non-zero while pending
    fake = FakeGh((("pr", "checks"), [pending, pending, js([check("ci", "pass"), check("lint", "skipping")])]))
    gh, clock = make(fake)
    result = ship.wait_for_checks(gh, REPO, 4, 900)
    assert result.result == "passed" and result.counts == {"pass": 1, "skipping": 1}
    assert clock.sleeps == [15, 15]
    assert fake.calls[0] == ["pr", "checks", "4", "--repo", REPO, "--json", "name,state,bucket"]


def test_checks_fail_is_read_from_a_non_zero_exit():
    fake = FakeGh((("pr", "checks"), js([check("ci", "fail", "FAILURE"), check("lint", "pass"), check("e2e", "fail")], 1)))
    gh, clock = make(fake)
    result = ship.wait_for_checks(gh, REPO, 4, 900)
    assert result.result == "failed" and result.failed == ["ci", "e2e"] and clock.sleeps == []


def test_checks_cancel_counts_as_failed():
    gh, _ = make(FakeGh((("pr", "checks"), js([check("ci", "cancel", "CANCELLED")], 1))))
    result = ship.wait_for_checks(gh, REPO, 4, 900)
    assert result.result == "failed" and result.failed == ["ci"]


def test_no_checks_reported_means_none_after_the_grace_period():
    fake = FakeGh((("pr", "checks"), out("no checks reported on the 'factory/r1' branch", 1)))
    gh, clock = make(fake)
    result = ship.wait_for_checks(gh, REPO, 4, 900)
    assert result.result == "none"
    assert sum(clock.sleeps) == 60 and len(fake.calls) == 5  # polled at 0, 15, 30, 45, 60 s


def test_an_empty_list_is_also_none_after_the_grace_period_and_checks_that_appear_win():
    gh, clock = make(FakeGh((("pr", "checks"), js([]))))
    assert ship.wait_for_checks(gh, REPO, 4, 900).result == "none" and sum(clock.sleeps) == 60
    late = FakeGh((("pr", "checks"), [out("no checks reported", 1), out("no checks reported", 1), js([check("ci", "pass")])]))
    gh, clock = make(late)
    assert ship.wait_for_checks(gh, REPO, 4, 900).result == "passed" and sum(clock.sleeps) == 30


def test_checks_timeout():
    fake = FakeGh((("pr", "checks"), js([check("ci", "pending", "QUEUED")], 8)))
    gh, clock = make(fake)
    result = ship.wait_for_checks(gh, REPO, 4, 100)
    assert result.result == "timeout" and result.counts == {"pending": 1}
    assert sum(clock.sleeps) == 100  # the last sleep is shortened to the time left


def test_unreadable_checks_output_gives_up_with_an_error():
    gh, _ = make(FakeGh((("pr", "checks"), out("HTTP 502 bad gateway", 1))))
    result = ship.wait_for_checks(gh, REPO, 4, 900)
    assert result.result == "error" and "502" in result.error


def test_a_transient_unreadable_poll_is_survived():
    fake = FakeGh((("pr", "checks"), [out("HTTP 502", 1), js([check("ci", "pass")])]))
    gh, _ = make(fake)
    assert ship.wait_for_checks(gh, REPO, 4, 900).result == "passed"


# ---- merge ----

def test_merge_is_a_squash_pinned_to_the_pushed_sha_and_reads_the_merge_commit():
    fake = FakeGh((("pr", "merge"), out("Merged")), (("pr", "view"), out("deadbeef1234\n")))
    gh, _ = make(fake)
    result = ship.merge_pr(gh, REPO, 4, "abc123")
    assert result == ship.MergeResult(True, "deadbeef1234")
    merge = fake.ran("pr", "merge")[0]
    assert merge == ["pr", "merge", "4", "--repo", REPO, "--squash", "--match-head-commit", "abc123"]
    assert not {"--admin", "--auto", "--delete-branch"} & set(merge)
    assert fake.ran("pr", "view")[0] == ["pr", "view", "4", "--repo", REPO, "--json", "mergeCommit",
                                         "--jq", ".mergeCommit.oid"]


def test_merge_succeeds_even_when_the_merge_commit_cannot_be_read():
    gh, _ = make(FakeGh((("pr", "merge"), out()), (("pr", "view"), out("boom", 1))))
    assert ship.merge_pr(gh, REPO, 4, "abc") == ship.MergeResult(True, "")


@pytest.mark.parametrize("message", [
    "X Pull request is not mergeable: At least 1 approving review is required by reviewers with write access.",
    "Review required",
    "the base branch policy requires a review required before merging",
])
def test_merge_blocked_by_a_required_review_says_a_person_must_approve(message):
    gh, _ = make(FakeGh((("pr", "merge"), out(message, 1))))
    result = ship.merge_pr(gh, REPO, 4, "abc")
    assert result.ok is False
    assert result.reason == "the repo requires an approving review; a person must approve and merge"


def test_merge_other_failures_report_the_redacted_gh_error():
    gh, _ = make(FakeGh((("pr", "merge"), out("head branch was modified. Review and try the merge again.", 1))))
    result = ship.merge_pr(gh, REPO, 4, "abc")
    assert result.ok is False and "head branch was modified" in result.reason


# ---- deploy ----

WORKFLOWS = [
    {"name": "CI", "path": ".github/workflows/ci.yml", "state": "active"},
    {"name": "Release", "path": ".github/workflows/Deploy-Prod.yml", "state": "active"},
    {"name": "Deploy old", "path": ".github/workflows/old.yml", "state": "disabled_manually"},
]
DONE = {"databaseId": 77, "status": "completed", "conclusion": "success", "url": "https://github.com/acme/shop/actions/runs/77"}


def test_deploy_finds_the_workflow_and_watches_the_run_a_push_started():
    running = {**DONE, "status": "in_progress", "conclusion": ""}
    fake = FakeGh((("workflow", "list"), js(WORKFLOWS)),
                  (("run", "list"), js([{**running, "event": "push"}])),
                  (("run", "view"), [js({"status": "in_progress", "conclusion": "", "url": "u"}),
                                     js({"status": "completed", "conclusion": "success", "url": DONE["url"]})]))
    gh, clock = make(fake)
    result = ship.run_deploy(gh, REPO, "main", "mergesha", "", 900)
    assert (result.ok, result.workflow, result.triggered, result.conclusion, result.url) == (
        True, "Deploy-Prod.yml", False, "success", DONE["url"])
    assert fake.ran("workflow", "list")[0] == ["workflow", "list", "--repo", REPO, "--json", "name,path,state"]
    assert fake.ran("run", "list") == [["run", "list", "--repo", REPO, "--workflow", "Deploy-Prod.yml", "--commit",
                                        "mergesha", "--json", "databaseId,status,conclusion,url,event"]]
    assert fake.ran("workflow", "run") == []
    assert fake.ran("run", "view")[0] == ["run", "view", "77", "--repo", REPO, "--json", "status,conclusion,url"]


def test_deploy_uses_the_configured_workflow_by_basename_without_listing():
    fake = FakeGh((("run", "list"), js([{**DONE, "event": "push"}])))
    gh, _ = make(fake)
    result = ship.run_deploy(gh, REPO, "main", "sha", ".github/workflows/ship-it.yml", 900)
    assert result.ok and result.workflow == "ship-it.yml" and fake.ran("workflow", "list") == []
    assert fake.calls[0][fake.calls[0].index("--workflow") + 1] == "ship-it.yml"


def test_deploy_without_a_matching_workflow():
    only_ci = [WORKFLOWS[0], WORKFLOWS[2]]  # the disabled "Deploy old" does not count
    gh, _ = make(FakeGh((("workflow", "list"), js(only_ci))))
    result = ship.run_deploy(gh, REPO, "main", "sha", "", 900)
    assert result.ok is False and result.reason == "no deploy workflow found"


def test_deploy_triggers_workflow_dispatch_and_finds_the_new_run():
    new = {"databaseId": 91, "status": "queued", "conclusion": "", "url": "u91"}
    fake = FakeGh((("workflow", "list"), js(WORKFLOWS)), (("run", "list"), js([])), (("workflow", "run"), out()),
                  (("run", "view"), js({"status": "completed", "conclusion": "success", "url": "u91"})))
    gh, clock = make(fake)
    # the push-triggered lookup finds nothing; after the dispatch the run list shows an old run and the new one
    after = js([{**new, "databaseId": 50, "createdAt": iso(clock, -3600)},
                {**new, "createdAt": iso(clock, 70)}, {**new, "databaseId": 60, "createdAt": iso(clock, 65)}])
    fake.on(("run", "list", "--repo", REPO, "--workflow", "Deploy-Prod.yml", "--event"), after)
    result = ship.run_deploy(gh, REPO, "main", "mergesha", "", 900)
    assert (result.ok, result.triggered, result.conclusion, result.url) == (True, True, "success", "u91")
    assert fake.ran("workflow", "run") == [["workflow", "run", "Deploy-Prod.yml", "--repo", REPO, "--ref", "main"]]
    assert fake.ran("run", "view")[0][2] == "91"  # the newest run created at or after the trigger
    commit_polls = [c for c in fake.ran("run", "list") if "--commit" in c]
    assert len(commit_polls) == 7 and sum(clock.sleeps) >= 60  # waited 60 s for a push-triggered run first
    event_poll = [c for c in fake.ran("run", "list") if "--event" in c][0]
    assert event_poll[6:] == ["--event", "workflow_dispatch", "--branch", "main", "--json",
                              "databaseId,status,conclusion,url,createdAt", "--limit", "5"]


def test_deploy_dispatch_allows_clock_skew_but_not_older_runs():
    def scenario(offset):
        fake = FakeGh((("workflow", "list"), js(WORKFLOWS)), (("workflow", "run"), out()),
                      (("run", "view"), js({"status": "completed", "conclusion": "success", "url": "u"})))
        gh, clock = make(fake)
        fake.on(("run", "list", "--repo", REPO, "--workflow", "Deploy-Prod.yml", "--commit"), js([]))
        fake.on(("run", "list", "--repo", REPO, "--workflow", "Deploy-Prod.yml", "--event"),
                js([{"databaseId": 5, "status": "queued", "conclusion": "", "url": "u", "createdAt": iso(clock, offset)}]))
        return ship.run_deploy(gh, REPO, "main", "sha", "", 900)

    # the trigger happens 60 s into the fake clock; a run created up to 30 s before it still counts
    assert scenario(35).ok is True
    for too_old in (25, -3600):
        missing = scenario(too_old)
        assert missing.ok is False and "did not appear" in missing.reason and missing.triggered is True


def test_deploy_dispatch_rejected_reports_gh_message():
    fake = FakeGh((("workflow", "list"), js(WORKFLOWS)), (("run", "list"), js([])),
                  (("workflow", "run"), out("HTTP 422: Workflow does not have 'workflow_dispatch' trigger", 1)))
    gh, _ = make(fake)
    result = ship.run_deploy(gh, REPO, "main", "sha", "", 900)
    assert result.ok is False and "workflow_dispatch" in result.reason


def test_deploy_run_failure():
    fake = FakeGh((("run", "list"), js([{**DONE, "status": "in_progress", "conclusion": ""}])),
                  (("run", "view"), js({"status": "completed", "conclusion": "failure", "url": "u"})))
    gh, _ = make(fake)
    result = ship.run_deploy(gh, REPO, "main", "sha", "deploy.yml", 900)
    assert result.ok is False and result.conclusion == "failure" and "failure" in result.reason and result.url == "u"


def test_deploy_watch_timeout():
    fake = FakeGh((("run", "list"), js([{**DONE, "status": "in_progress", "conclusion": ""}])),
                  (("run", "view"), js({"status": "in_progress", "conclusion": "", "url": "u"})))
    gh, clock = make(fake)
    result = ship.run_deploy(gh, REPO, "main", "sha", "deploy.yml", 100)
    assert result.ok is False and result.conclusion == "timeout" and "100s" in result.reason
    assert sum(clock.sleeps) == 100


def test_deploy_survives_a_failed_poll_while_watching():
    fake = FakeGh((("run", "list"), js([{**DONE, "status": "queued", "conclusion": ""}])),
                  (("run", "view"), [out("HTTP 502", 1), js({"status": "completed", "conclusion": "success", "url": "u"})]))
    gh, _ = make(fake)
    assert ship.run_deploy(gh, REPO, "main", "sha", "deploy.yml", 900).ok is True


# ---- the whole delivery ----

PR_URL = "https://github.com/acme/shop/pull/12"


def run_input(tmp_path, *, verdict="full_green", features=None, build=GREEN, events=None, url="https://github.com/acme/shop",
              **settings) -> ShipInput:
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    return ShipInput(
        settings=Settings(push=True, **settings), url=url, branch=BRANCH, run_id="r1", ref=None, pushed_sha="pushedsha",
        verdict=verdict, features=features if features is not None else [feature()], build=build,
        events=events or [], body="# Run report: r1\n", problem="# Build a cart\nplease", run_dir=run_dir,
        log=RunLog(run_dir / "events.jsonl"),
    )


def kinds(inp: ShipInput) -> dict[str, dict]:
    return {e["kind"]: e for e in inp.log.read()}


def happy_fake(checks=None) -> FakeGh:
    return FakeGh(
        (("repo", "view"), out("main")), (("pr", "list"), js([])), (("pr", "create"), out(PR_URL)),
        (("pr", "review"), out()), (("pr", "checks"), js(checks if checks is not None else [check("ci", "pass")])),
        (("pr", "merge"), out()), (("pr", "view"), out("mergesha")),
    )


def test_deliver_opens_a_pr_and_posts_the_review_and_stops_there_by_default(tmp_path):
    inp = run_input(tmp_path)
    fake = happy_fake()
    gh, _ = make(fake)
    result = ship.deliver(inp, gh)
    assert (result.pr_number, result.pr_url, result.merged) == (12, PR_URL, False)
    ev = kinds(inp)
    assert ev["pr"]["ok"] is True and ev["pr"]["action"] == "created" and ev["pr"]["number"] == 12
    assert ev["pr"]["draft"] is False and ev["pr"]["base"] == "main" and ev["pr"]["url"] == PR_URL
    assert ev["pr_review"]["ok"] is True
    assert "merge" not in ev and "pr_checks" not in ev and "deploy" not in ev
    assert fake.ran("pr", "merge") == []
    assert (inp.run_dir / "pr-body.md").read_text(encoding="utf-8") == "# Run report: r1\n"
    assert (inp.run_dir / "pr-review.md").read_text(encoding="utf-8").startswith("## Factory review")
    assert "--body-file" in fake.ran("pr", "create")[0] and "factory: Build a cart" in fake.ran("pr", "create")[0]


@pytest.mark.parametrize("verdict, build, draft", [
    ("full_green", GREEN, False), ("partial", GREEN, True), ("full_green", BuildResult("failed", ["x"], ""), True),
    ("full_green", BuildResult("not_checked", [], ""), False), ("full_green", None, False),
])
def test_deliver_draft_follows_verdict_and_build(tmp_path, verdict, build, draft):
    inp = run_input(tmp_path, verdict=verdict, build=build)
    fake = happy_fake()
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    assert kinds(inp)["pr"]["draft"] is draft and ("--draft" in fake.ran("pr", "create")[0]) is draft


def test_deliver_review_comment_can_be_switched_off(tmp_path):
    inp = run_input(tmp_path, pr_review=False)
    fake = happy_fake()
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    assert fake.ran("pr", "review") == [] and "pr_review" not in kinds(inp)


def test_deliver_uses_pr_base_and_ref(tmp_path):
    inp = run_input(tmp_path, pr_base="release")
    fake = happy_fake()
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    assert fake.ran("pr", "create")[0][fake.ran("pr", "create")[0].index("--base") + 1] == "release"
    assert fake.ran("repo", "view") == []


def test_deliver_failures_are_events_not_exceptions(tmp_path):
    inp = run_input(tmp_path, merge=True)
    gh, _ = make(FakeGh((("repo", "view"), out("main")), (("pr", "list"), out("HTTP 401: bad credentials", 1))))
    result = ship.deliver(inp, gh)
    ev = kinds(inp)
    assert result.pr_number is None and ev["pr"]["ok"] is False and "401" in ev["pr"]["error"]
    assert ev["merge"]["ok"] is False and "no pull request" in ev["merge"]["reason"]

    inp = run_input(tmp_path)
    gh, _ = make(FakeGh(((), FileNotFoundError("gh"))))
    ship.deliver(inp, gh)
    assert "gh CLI not installed" in kinds(inp)["pr"]["error"]


def test_deliver_skips_a_non_github_url(tmp_path):
    inp = run_input(tmp_path, url="https://gitlab.com/acme/shop")
    fake = FakeGh()
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    ev = kinds(inp)["pr"]
    assert ev["ok"] is False and ev["skipped"] is True and "GitHub" in ev["reason"] and fake.calls == []


def test_deliver_review_failure_is_logged_and_the_pr_stays(tmp_path):
    inp = run_input(tmp_path)
    fake = happy_fake().on(("pr", "review"), out("HTTP 422: cannot review", 1))
    gh, _ = make(fake)
    result = ship.deliver(inp, gh)
    assert result.pr_number == 12
    assert kinds(inp)["pr_review"]["ok"] is False and "cannot review" in kinds(inp)["pr_review"]["error"]


def test_deliver_merge_blocked_by_a_gate_does_not_poll_or_merge(tmp_path):
    inp = run_input(tmp_path, merge=True, deploy=True, verdict="partial", features=[feature(approved=False)])
    fake = happy_fake()
    gh, _ = make(fake)
    result = ship.deliver(inp, gh)
    ev = kinds(inp)
    assert ev["merge"]["ok"] is False and len(ev["merge"]["blocked"]) == 2
    assert fake.ran("pr", "checks") == [] and fake.ran("pr", "merge") == [] and result.merged is False
    assert ev["deploy"]["ok"] is False and "not merged" in ev["deploy"]["reason"]


def test_deliver_waits_for_checks_then_merges(tmp_path):
    inp = run_input(tmp_path, merge=True)
    pending = js([check("ci", "pending", "IN_PROGRESS")], 8)
    fake = happy_fake()
    fake.on(("pr", "checks"), [pending, js([check("ci", "pass")])])
    gh, clock = make(fake)
    result = ship.deliver(inp, gh)
    ev = kinds(inp)
    assert result.merged is True
    assert ev["pr_checks"]["result"] == "passed" and ev["pr_checks"]["counts"] == {"pass": 1}
    assert ev["merge"]["ok"] is True and ev["merge"]["sha"] == "mergesha"
    assert fake.ran("pr", "merge")[0][-2:] == ["--match-head-commit", "pushedsha"]
    assert "deploy" not in ev and clock.sleeps == [15]


def test_deliver_failed_checks_block_the_merge(tmp_path):
    inp = run_input(tmp_path, merge=True, deploy=True)
    fake = happy_fake([check("ci", "fail"), check("lint", "pass")])
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    ev = kinds(inp)
    assert ev["pr_checks"]["result"] == "failed" and ev["pr_checks"]["failed"] == ["ci"]
    assert ev["merge"]["ok"] is False and "ci" in ev["merge"]["reason"] and fake.ran("pr", "merge") == []
    assert ev["deploy"]["ok"] is False


def test_deliver_checks_timeout_blocks_the_merge(tmp_path):
    inp = run_input(tmp_path, merge=True, checks_timeout_s=30)
    fake = happy_fake([check("ci", "pending")])
    gh, _ = make(fake)
    ship.deliver(inp, gh)
    ev = kinds(inp)
    assert ev["pr_checks"]["result"] == "timeout" and ev["merge"]["ok"] is False and fake.ran("pr", "merge") == []


def test_deliver_no_checks_still_merges_after_the_grace_period(tmp_path):
    inp = run_input(tmp_path, merge=True)
    fake = happy_fake().on(("pr", "checks"), out("no checks reported on the branch", 1))
    gh, clock = make(fake)
    ship.deliver(inp, gh)
    assert kinds(inp)["pr_checks"]["result"] == "none" and kinds(inp)["merge"]["ok"] is True and sum(clock.sleeps) == 60


def test_deliver_review_required_is_a_clear_unmerged_reason(tmp_path):
    inp = run_input(tmp_path, merge=True)
    fake = happy_fake().on(("pr", "merge"), out("At least 1 approving review is required", 1))
    gh, _ = make(fake)
    result = ship.deliver(inp, gh)
    ev = kinds(inp)["merge"]
    assert result.merged is False and ev["ok"] is False and "a person must approve" in ev["reason"]


def test_deliver_deploys_after_the_merge_and_logs_the_run(tmp_path):
    inp = run_input(tmp_path, merge=True, deploy=True, deploy_workflow="deploy.yml")
    fake = happy_fake()
    fake.on(("run", "list"), js([{**DONE, "event": "push"}]))
    gh, _ = make(fake)
    result = ship.deliver(inp, gh)
    dep = kinds(inp)["deploy"]
    assert result.merged is True
    assert (dep["ok"], dep["workflow"], dep["triggered"], dep["conclusion"], dep["url"]) == (
        True, "deploy.yml", False, "success", DONE["url"])
    assert fake.ran("run", "list")[0][fake.ran("run", "list")[0].index("--commit") + 1] == "mergesha"


def test_deliver_never_raises_even_when_a_step_blows_up(tmp_path, monkeypatch):
    inp = run_input(tmp_path)
    gh, _ = make(happy_fake())
    monkeypatch.setattr(ship, "write_atomic", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    result = ship.deliver(inp, gh)
    assert result.pr_number is None and "disk full" in kinds(inp)["ship_error"]["error"]


def test_pr_body_is_capped(tmp_path):
    inp = run_input(tmp_path)
    inp.body = "x" * 200_000
    gh, _ = make(happy_fake())
    ship.deliver(inp, gh)
    assert len((inp.run_dir / "pr-body.md").read_text(encoding="utf-8")) <= 60000
