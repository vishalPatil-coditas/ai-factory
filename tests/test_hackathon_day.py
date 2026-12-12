"""Hackathon day: a root Vitest config, a database that does not start, Factory Floor messages, GitHub issues as
change requests, the browser check, and the trail committed into the repo."""

import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from factory import browser, floor, issues, runner, services, trail, vitest_workspace
from factory.config import Settings
from factory.events import RunLog
from factory.proc import ProcessOutcome
from factory.stack_setup import ServicesDown, StackUnknown
from factory.state import FeatureState, RunState
from factory.workspace import commit_all, create_run


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


# ---- root Vitest config ----

def _workspace(root: Path, api_vitest: bool) -> Path:
    write(root / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n")
    write(root / "package.json", json.dumps({"name": "shop", "devDependencies": {"vitest": "^4"}}))
    api = {"name": "api", **({"devDependencies": {"vitest": "^4"}} if api_vitest else {})}
    write(root / "apps/api/package.json", json.dumps(api))
    write(root / "apps/web/package.json", json.dumps({"name": "web"}))
    return root


def test_root_projects_config_runs_once_at_the_root(tmp_path):
    repo = _workspace(tmp_path, api_vitest=True)
    write(repo / "vitest.config.ts", "export default { test: { projects: ['apps/*'] } }\n")
    assert vitest_workspace.plan(repo) == ["."]


def test_root_vitest_without_package_vitest_runs_at_the_root(tmp_path):
    repo = _workspace(tmp_path, api_vitest=False)
    assert vitest_workspace.plan(repo) == ["."]


def test_package_vitest_without_root_projects_runs_per_package(tmp_path):
    repo = _workspace(tmp_path, api_vitest=True)
    assert vitest_workspace.plan(repo) == ["apps/api"]


def test_root_run_keeps_classnames_unprefixed(tmp_path, monkeypatch):
    repo = _workspace(tmp_path, api_vitest=False)
    monkeypatch.chdir(repo)
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        report = Path(cmd[-1].split("=", 1)[1])
        report.write_text('<testsuites><testsuite name="s"><testcase classname="apps/api/a.test.ts" name="t"/>'
                          "</testsuite></testsuites>", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    out = tmp_path / "junit.xml"
    assert vitest_workspace.main([str(out)], run=run) == 0
    assert seen[0][:3] == ["pnpm", "--dir", "."]
    assert 'classname="apps/api/a.test.ts"' in out.read_text(encoding="utf-8")


# ---- the database does not start ----

def _compose_repo(tmp_path: Path) -> Path:
    write(tmp_path / "compose.yaml", "services: {}\n")
    return tmp_path


def _runs(results: list[int]):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=results.pop(0) if results else 0, stdout="docker: not running", stderr="")
    return run, calls


def test_services_failure_asks_and_retries(tmp_path):
    repo, log = _compose_repo(tmp_path), RunLog(tmp_path / "e.jsonl")
    run, calls = _runs([1, 0])
    asked = []
    assert services.ensure(repo, Settings(), log, lambda q: asked.append(q) or "retry", run=run) is True
    assert len(calls) == 2 and asked[0].id == "services-1" and "docker: not running" in asked[0].question
    assert [e["answer"] for e in log.read() if e["kind"] == "services_failed"] == ["retry"]


def test_services_failure_continue_goes_on(tmp_path):
    run, _ = _runs([1])
    assert services.ensure(_compose_repo(tmp_path), Settings(), RunLog(tmp_path / "e.jsonl"),
                           lambda q: "Continue without it", run=run) is True


def test_services_failure_without_answer_stops(tmp_path):
    run, calls = _runs([1])
    assert services.ensure(_compose_repo(tmp_path), Settings(), RunLog(tmp_path / "e.jsonl"),
                           lambda q: None, run=run) is False
    assert len(calls) == 1


def test_services_failure_stops_after_the_last_retry(tmp_path):
    run, calls = _runs([1, 1, 1])
    assert services.ensure(_compose_repo(tmp_path), Settings(), RunLog(tmp_path / "e.jsonl"),
                           lambda q: "retry", run=run) is False
    assert len(calls) == services.MAX_ASKS


def test_services_down_ends_the_run_as_needs_input():
    assert issubclass(ServicesDown, StackUnknown)
    assert ServicesDown.verdict == "needs_input" and StackUnknown.verdict == "stack_unknown"
    assert "needs_input" in runner.VERDICTS


# ---- Factory Floor ----

EVENTS = [
    {"ts": 1, "agent": "orchestrator", "kind": "run_start", "run_id": "r1", "team": "t"},
    {"ts": 2, "agent": "manager", "kind": "llm_call", "alias": "cheap", "model": "qwen", "prompt_tokens": 100,
     "completion_tokens": 10},
    {"ts": 3, "agent": "coder", "kind": "llm_call", "alias": "coder", "prompt_tokens": 50, "completion_tokens": 5},
    {"ts": 4, "agent": "manager", "kind": "llm_call", "alias": "cheap", "model": "qwen", "prompt_tokens": 1,
     "completion_tokens": 1},
]


def test_heartbeat_has_the_slide_fields():
    status = {"station": "build", "verdict": None, "questions": [], "stuck_on": None, "tests_passed": 41,
              "tests_total": 44, "task_total": 3, "task_index": 2, "task_title": "Tags API",
              "human_input": {"answered": ["q1", "q2"], "resumes": 1}}
    hb = floor.heartbeat(status, EVENTS)
    assert hb["type"] == "heartbeat" and hb["stage"] == "build" and hb["status"] == "working"
    assert hb["tests"] == {"passed": 41, "failed": 3} and hb["human_interventions"] == 3
    assert "Tags API" in hb["now"]
    assert hb["usage"]["by_model"] == [{"model": "qwen", "input_tokens": 101, "output_tokens": 11},
                                       {"model": "coder", "input_tokens": 50, "output_tokens": 5}]


def test_status_words():
    assert floor.heartbeat({"questions": [{"id": "q"}]}, [])["status"] == "waiting_on_human"
    assert floor.heartbeat({"stuck_on": "rate limited by the model provider"}, [])["status"] == "blocked"
    final = floor.done({"verdict": "partial", "features_done": 1, "task_total": 2, "station": "done"}, [])
    assert final["type"] == "done" and final["status"] == "done" and "partial, 1 of 2" in final["now"]


class _Response:
    status = 202

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_send_uses_the_token_from_the_environment(tmp_path):
    sent = []

    def opener(request, timeout):
        sent.append(request)
        return _Response()

    settings = Settings(floor_url="http://floor:8787/v1/events")
    log = RunLog(tmp_path / "e.jsonl")
    assert floor.send(floor.stages(), settings, log, opener=opener, env={"FLOOR_TOKEN": "abc"}) is True
    assert sent[0].get_header("Authorization") == "Bearer abc"
    assert json.loads(sent[0].data)["stages"][0] == "understand"
    event = log.read()[-1]
    assert event["kind"] == "floor" and event["ok"] and "abc" not in json.dumps(event)


def test_send_never_raises_and_is_off_without_url(tmp_path):
    def opener(request, timeout):
        raise OSError("no network")

    settings = Settings(floor_url="http://floor:8787/v1/events", status_retries=0)
    assert floor.send({"type": "heartbeat"}, settings, RunLog(tmp_path / "e.jsonl"), opener=opener, env={},
                      sleep=lambda s: None) is False
    assert floor.send({"type": "heartbeat"}, Settings(), None) is False


def test_floor_events_are_not_progress(tmp_path):
    from datetime import datetime, timezone

    from factory.reporter import build_status

    events = [*EVENTS, {"ts": 5, "agent": "reporter", "kind": "floor", "type": "heartbeat", "ok": True}]
    assert build_status(events, datetime.now(timezone.utc))["last_event"]["kind"] == "llm_call"


# ---- GitHub issues ----

class FakeGh:
    def __init__(self, listing: list[dict] | None, code: int = 0):
        self.listing, self.code, self.calls = listing, code, []

    def run(self, args, timeout=60):
        self.calls.append(args)
        return ProcessOutcome(returncode=self.code, output=json.dumps(self.listing) if self.code == 0 else "boom",
                              timed_out=False)


URL = "https://github.com/acme/shop.git"
SINCE = 1_800_000_000.0  # 2027-01-15


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def test_new_issues_become_change_requests_once(tmp_path):
    listing = [
        {"number": 3, "title": "Add tags", "body": "Tasks can have tags.", "createdAt": _iso(SINCE + 60)},
        {"number": 1, "title": "Old backlog", "body": "", "createdAt": _iso(SINCE - 60)},
        {"number": 4, "title": "factory: CI checks failed: test", "body": "", "createdAt": _iso(SINCE + 90)},
    ]
    log = RunLog(tmp_path / "e.jsonl")
    queued = issues.poll(tmp_path, URL, SINCE, Settings(), log, gh=FakeGh(listing))
    assert len(queued) == 1
    text = (tmp_path / "changes" / f"{queued[0]}.md").read_text(encoding="utf-8")
    assert text.startswith("GitHub issue #3: Add tags") and "Tasks can have tags." in text
    assert issues.poll(tmp_path, URL, SINCE, Settings(), log, gh=FakeGh(listing)) == []  # never twice
    assert [e["number"] for e in log.read() if e["kind"] == "issue_taken"] == [3]


def test_issue_poll_failures_are_logged_not_raised(tmp_path):
    log = RunLog(tmp_path / "e.jsonl")
    assert issues.poll(tmp_path, URL, SINCE, Settings(), log, gh=FakeGh(None, code=1)) == []
    assert log.read()[-1]["kind"] == "issues_poll" and log.read()[-1]["ok"] is False
    assert issues.poll(tmp_path, "/local/repo", SINCE, Settings(), log, gh=FakeGh([])) == []
    assert issues.poll(tmp_path, URL, SINCE, Settings(issues=False), log, gh=FakeGh([])) == []


def test_wait_for_issues_is_off_by_default(tmp_path):
    s = SimpleNamespace(settings=Settings(), state=SimpleNamespace(url=URL))
    assert runner._wait_for_issues(s) is False


def test_wait_for_issues_returns_when_one_arrives(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(runner, "_now", lambda: clock[0])
    monkeypatch.setattr(runner, "_sleep", lambda sec: clock.__setitem__(0, clock[0] + sec))
    polls = []
    monkeypatch.setattr(runner, "poll_issues", lambda *a: polls.append(1) or (["cr-1"] if len(polls) == 2 else []))
    s = SimpleNamespace(settings=Settings(issues_watch_s=600), state=SimpleNamespace(url=URL, features=[]),
                        paths=SimpleNamespace(run_dir=tmp_path), log=RunLog(tmp_path / "e.jsonl"), deadline=10_000,
                        issues_since=1.0)
    assert runner._wait_for_issues(s) is True
    assert clock[0] == 2 * runner.ISSUE_POLL_S


def test_wait_for_issues_ends_at_the_watch_limit(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(runner, "_now", lambda: clock[0])
    monkeypatch.setattr(runner, "_sleep", lambda sec: clock.__setitem__(0, clock[0] + sec))
    monkeypatch.setattr(runner, "poll_issues", lambda *a: [])
    s = SimpleNamespace(settings=Settings(issues_watch_s=150), state=SimpleNamespace(url=URL, features=[]),
                        paths=SimpleNamespace(run_dir=tmp_path), log=RunLog(tmp_path / "e.jsonl"), deadline=10_000,
                        issues_since=1.0)
    assert runner._wait_for_issues(s) is False
    assert clock[0] == 150 and s.log.read()[-1]["kind"] == "issues_wait_end"


# ---- browser check ----

def _app_repo(tmp_path: Path, scripts: dict) -> Path:
    write(tmp_path / "repo/package.json", json.dumps({"name": "app", "scripts": scripts}))
    return tmp_path / "repo"


def test_start_command_choice(tmp_path):
    assert browser.start_command(_app_repo(tmp_path, {"dev": "vite"}), []) == ["npm", "run", "dev"]
    repo = _app_repo(tmp_path / "b", {})
    write(repo / "pnpm-workspace.yaml", "packages: ['apps/*']\n")
    assert browser.start_command(repo, []) == ["pnpm", "-r", "--parallel", "run", "dev"]
    assert browser.start_command(repo, ["make", "up"]) == ["make", "up"]
    assert browser.start_command(_app_repo(tmp_path / "c", {}), []) is None


class FakeProc:
    def __init__(self, exit_code=None):
        self.returncode, self.killed, self.pid = exit_code, False, -1  # never a real process group

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.returncode


def test_browser_check_passes_and_stops_the_app(tmp_path, monkeypatch):
    repo, log = _app_repo(tmp_path, {"dev": "vite"}), RunLog(tmp_path / "e.jsonl")
    proc = FakeProc()
    monkeypatch.setattr(browser, "kill_tree", lambda p: setattr(p, "returncode", -9))
    up = iter([False, False, True])
    result = {"ok": True, "pages": [{"path": "/", "status": 200, "screenshot": "page-1.png"}], "error": ""}
    record = browser.check_app(repo, tmp_path / "run", Settings(), log, popen=lambda *a, **k: proc,
                               is_up=lambda url: next(up), run_check=lambda *a: result, sleep=lambda s: None)
    assert record["status"] == "passed" and record["screenshots"][0].endswith("browser/page-1.png")
    assert proc.returncode == -9  # stopped
    assert log.read()[-1]["kind"] == "browser_check"


def test_browser_check_skips_a_busy_port_and_a_dead_app(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "kill_tree", lambda p: setattr(p, "returncode", -9))
    repo, log = _app_repo(tmp_path, {"dev": "vite"}), RunLog(tmp_path / "e.jsonl")
    busy = browser.check_app(repo, tmp_path / "run", Settings(), log, popen=None, is_up=lambda url: True)
    assert busy["status"] == "not_checked" and "already answers" in busy["reason"]
    dead = browser.check_app(repo, tmp_path / "run", Settings(), log, popen=lambda *a, **k: FakeProc(1),
                             is_up=lambda url: False, sleep=lambda s: None)
    assert dead["status"] == "not_checked" and "exited (code 1)" in dead["reason"]
    failed = browser.check_app(repo, tmp_path / "run", Settings(), log, popen=lambda *a, **k: FakeProc(),
                               is_up=lambda url, it=iter([False, True]): next(it), sleep=lambda s: None,
                               run_check=lambda *a: {"ok": False, "pages": [{"page_errors": ["x"]}]})
    assert failed["status"] == "failed"
    assert browser.check_app(repo, tmp_path / "run", Settings(browser_check=False), log) is None
    assert browser.check_app(tmp_path / "none", tmp_path / "run", Settings(), log) is None


# ---- the trail ----

def _run_repo(tmp_path: Path):
    src = tmp_path / "src"
    write(src / "README.md", "# Shop\n\nA small shop.\n")
    write(src / ".prettierignore", "dist\n")
    write(src / "app.js", "export const x = 1\n")
    git(src, "init", "-q", "-b", "main")
    git(src, "-c", "user.name=dev", "-c", "user.email=dev@x", "add", "-A")
    git(src, "-c", "user.name=dev", "-c", "user.email=dev@x", "commit", "-qm", "init")
    paths = create_run(src, tmp_path / "runs", "r1", "factory", "factory@localhost")
    write(paths.repo / "app.js", "export const x = 2\n")
    commit_all(paths.repo, "f1")
    run_dir = paths.run_dir
    write(run_dir / "problem.md", "# Add tags\n\nTasks get tags.\n")
    write(run_dir / "features.json", json.dumps({"summary": "s", "assumptions": ["tags are lower case"],
                                                 "features": [{"id": "f1", "acceptance_criteria": ["a tag saves"]}]}))
    write(run_dir / "requests/f1.md", "# Feature f1: Tags\n")
    write(run_dir / "plans/f1.json", "{}")
    log = RunLog(run_dir / "events.jsonl")
    log.log("orchestrator", "stack_baseline", passed=10, failed=0)
    log.log("orchestrator", "llm_call", error="Authorization: Bearer sk-abcdefghijklmnopqrstuvwxyz123456")
    log.log("manager", "questions_done", answered=["q1"], defaulted=["q2"])
    state = RunState(run_id="r1", problem_path="p", repo_source="s", pristine=str(src), url=None, ref=None,
                     features=[FeatureState(id="f1", title="Tags", status="done", new_passed=3, new_total=3,
                                            holdout_passed=2, holdout_total=2, reviewer_approved=True)])
    prompts = tmp_path / "prompts"
    write(prompts / "coder.md", "You are the coder.\n")
    return paths, state, log, prompts


def test_trail_commits_logs_factory_md_and_readme(tmp_path):
    paths, state, log, prompts = _run_repo(tmp_path)
    shot = tmp_path / "page-1.png"
    shot.write_bytes(b"\x89PNG")
    sha = trail.write_trail(paths.repo, paths.run_dir, state, log.read(), "full_green", "# Add tags\n", prompts,
                            [shot])
    assert sha and git(paths.repo, "log", "-1", "--format=%an <%ae>").strip() == "factory <factory@localhost>"
    files = set(git(paths.repo, "show", "--name-only", "--format=", sha).split())
    assert {"FACTORY.md", "README.md", ".prettierignore", "factory-logs/r1/events.jsonl",
            "factory-logs/r1/requests/f1.md", "factory-logs/r1/prompts/coder.md",
            "factory-logs/r1/screenshots/page-1.png", "factory-logs/r1/readme-section.md"} <= files
    events = (paths.repo / "factory-logs/r1/events.jsonl").read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnop" not in events and "[redacted]" in events
    md = (paths.repo / "FACTORY.md").read_text(encoding="utf-8")
    assert "## How the factory works" in md and "f1 Tags: done; new tests 3 of 3" in md
    assert "Assumed: tags are lower case" in md and "Question q2 had no answer" in md
    readme = (paths.repo / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("# Shop\n\nA small shop.") and "- Tags: a tag saves" in readme
    assert (paths.repo / ".prettierignore").read_text(encoding="utf-8").endswith("factory-logs/\n")
    assert "coditas" not in (md + readme).lower()


def test_trail_rewrites_its_readme_section(tmp_path):
    paths, state, log, prompts = _run_repo(tmp_path)
    trail.write_trail(paths.repo, paths.run_dir, state, log.read(), "full_green", "p", prompts)
    state.features.append(FeatureState(id="f2", title="Filters", status="partial"))
    assert trail.write_trail(paths.repo, paths.run_dir, state, log.read(), "partial", "p", prompts)
    readme = (paths.repo / "README.md").read_text(encoding="utf-8")
    assert readme.count(trail.BEGIN) == 1 and "- Filters (partly done)" in readme
    assert git(paths.repo, "status", "--porcelain").strip() == ""


def test_services_held_by_the_operator_and_a_broken_seed_do_not_stop_the_run(tmp_path):
    """Run 20261212-113937: compose collided on a port the operator's own containers held, migrate worked, and the
    seed script was missing from the repo."""
    repo = _compose_repo(tmp_path)
    write(repo / "package.json", json.dumps({"scripts": {"db:migrate": "m", "db:seed": "s"}}))
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[:2] == ["docker", "compose"] and "up" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="Bind for 127.0.0.1:6379 failed: port is already "
                                                                    "allocated")
        failed = cmd[-1] == "db:seed"
        return SimpleNamespace(returncode=1 if failed else 0, stdout="ERR_MODULE_NOT_FOUND" if failed else "",
                               stderr="")

    asked = []
    assert services.ensure(repo, Settings(), RunLog(tmp_path / "e.jsonl"), asked.append, run=run) is True
    assert asked == [] and ["docker", "compose", "-f", "compose.yaml", "down"] in calls


def test_a_failing_migrate_still_asks_when_the_ports_are_taken(tmp_path):
    repo = _compose_repo(tmp_path)
    write(repo / "package.json", json.dumps({"scripts": {"db:migrate": "m"}}))

    def run(cmd, **kw):
        if "up" in cmd:
            return SimpleNamespace(returncode=1, stdout="address already in use", stderr="")
        return SimpleNamespace(returncode=1 if cmd[-1] == "db:migrate" else 0, stdout="ECONNREFUSED", stderr="")

    asked = []
    assert services.ensure(repo, Settings(), RunLog(tmp_path / "e.jsonl"), lambda q: asked.append(q),
                           run=run) is False
    assert "db:migrate" in asked[0].question


# ---- run 20261212-114318: review over test files, a misplaced hold-out, the FACTORY.md baseline ----

RUN_REVIEW = ('(c) criterion: "The change is limited to reordering the existing toggles in '
              'packages/frontend/src/components/layout/Header.tsx and updating assertions in '
              'packages/frontend/src/components/layout/Header.test.tsx." The diff adds '
              'packages/frontend/src/components/layout/factory_header_view_mode_order.test.tsx instead of updating '
              'Header.test.tsx; move the assertions into Header.test.tsx and remove the extra test files.')


def test_a_review_about_test_files_only_is_dropped():
    from factory.agents.reviewer import cited_only
    from factory.schemas import ReviewResult

    real = "(c) criterion: \"order\" packages/frontend/src/components/layout/Header.tsx still renders List first"
    secret = "(b) security: factory_header.test.tsx hard-codes an API token"
    result, dropped = cited_only(ReviewResult(approved=False, required_changes=[RUN_REVIEW]))
    assert result.approved and dropped == [RUN_REVIEW]
    result, _ = cited_only(ReviewResult(approved=False, required_changes=[RUN_REVIEW, real, secret]))
    assert result.required_changes == [real, secret]


def test_the_reviewer_never_sees_test_files_in_the_contract():
    from factory.agents import reviewer
    from factory.schemas import Plan, ReviewResult

    seen = {}

    class LLM:
        def complete_json(self, alias, messages, model, agent, retries):
            seen["prompt"] = messages[0]["content"]
            return ReviewResult(approved=True, required_changes=[])

    plan = Plan(summary="s", acceptance_criteria=["a"], tasks=[{"id": "t1", "description": "d", "files": ["x.ts"]}],
                test_plan=[], assumptions=[], contract=["src/Header.tsx", "src/Header.test.tsx", "Header"])
    reviewer.review("diff", "checklist", plan, LLM(), 0)
    contract = seen["prompt"].split("Fixed contract (use these names exactly):", 1)[1].split("Test status", 1)[0]
    assert "src/Header.tsx" in contract and "Header.test.tsx" not in contract


def test_a_hold_out_file_listed_as_visible_is_kept_hidden(tmp_path):
    from factory.agents.test_writer import _validating_models
    from factory.stacks import BUILTIN

    model = _validating_models(tmp_path, BUILTIN["pnpm-vitest"])
    files = model.model_validate({"files": [{"path": "src/factory_order.test.tsx", "content": "a"},
                                            {"path": "src/factory_order_holdout.test.tsx", "content": "b"}]})
    assert [f.path for f in files.files] == ["src/factory_order.test.tsx"]
    assert [f.path for f in files.holdout_files] == ["src/factory_order_holdout.test.tsx"]
    try:
        model.model_validate({"files": [{"path": "src/factory_order_holdout.test.tsx", "content": "b"}]})
    except ValueError as exc:
        assert "visible test file" in str(exc)
    else:
        raise AssertionError("a test set with only a hold-out file must be rejected")


def test_factory_md_names_flaky_baseline_failures_and_a_readable_command(tmp_path):
    from factory.stacks import BUILTIN

    state = RunState(run_id="r1", problem_path="p", repo_source="s", pristine="x", url=None, ref=None,
                     profile=BUILTIN["pnpm-vitest"])
    events = [{"kind": "stack_baseline", "passed": 467, "failed": 34}, {"kind": "baseline", "passed": 520, "failed": 0}]
    lines = "\n".join(trail._tested_lines(state, events))
    assert "34 failing" in lines and "0 failed: the others are flaky" in lines
    assert "`python -m factory.vitest_workspace <junit report>`" in lines and "{python}" not in lines
