"""The hackathon stack: a pnpm workspace tested with Vitest, a PostgreSQL database for the API tests, and a run that
pushes its own commits to main."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from factory import runner, services, vitest_workspace
from factory.config import Settings
from factory.events import RunLog
from factory.intake import push_target
from factory.reporter import delivery_lines
from factory.stacks import BUILTIN, detect_profiles, install_commands
from factory.verifier import parse_junit_files
from factory.workspace import commit_all, create_run


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def pnpm_repo(root: Path, scripts: dict | None = None) -> Path:
    write(root / "pnpm-workspace.yaml", "packages:\n  - 'apps/*'\n  - '!apps/legacy'\n")
    write(root / "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
    write(root / "package.json", json.dumps({"name": "shop", "scripts": scripts or {}}))
    write(root / "apps/api/package.json", json.dumps({"name": "@shop/api", "devDependencies": {"vitest": "^4"}}))
    write(root / "apps/web/package.json", json.dumps({"name": "@shop/web"}))
    write(root / "apps/web/vitest.config.ts", "export default {}\n")
    write(root / "apps/legacy/package.json", json.dumps({"name": "legacy", "devDependencies": {"vitest": "^1"}}))
    write(root / "apps/docs/package.json", json.dumps({"name": "docs"}))
    return root


REPORT = """<?xml version="1.0" encoding="UTF-8"?>
<testsuites><testsuite name="src/{f}" tests="2" failures="{n}">
<testcase classname="src/{f}" name="works" file="src/{f}"/>
<testcase classname="src/{f}" name="also works">{failure}</testcase>
</testsuite></testsuites>"""


def report(f: str, failed: bool = False) -> str:
    return REPORT.format(f=f, n=int(failed), failure='<failure message="boom"/>' if failed else "")


# ---- 1. the workspace test runner ----

def test_packages_follow_the_workspace_globs_and_exclusions(tmp_path):
    repo = pnpm_repo(tmp_path)
    assert vitest_workspace.packages(repo) == ["apps/api", "apps/docs", "apps/web"]
    assert [p for p in vitest_workspace.packages(repo) if vitest_workspace.uses_vitest(repo / p)] == \
        ["apps/api", "apps/web"]


def fake_vitest(results: dict[str, tuple[int, str | None]], calls: list):
    """results: package -> (exit code, report xml or None)."""
    def run(cmd, cwd, env, timeout):
        package = cmd[cmd.index("--dir") + 1]
        calls.append(cmd)
        code, xml = results[package]
        if xml is not None:
            out = Path(next(a for a in cmd if a.startswith("--outputFile.junit=")).split("=", 1)[1])
            out.write_text(xml, encoding="utf-8")
        return SimpleNamespace(returncode=code)
    return run


def test_every_package_runs_and_the_ids_name_the_file_from_the_repo_root(tmp_path, monkeypatch):
    repo = pnpm_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    calls: list = []
    out = tmp_path / "junit.xml"
    code = vitest_workspace.main([str(out)], run=fake_vitest(
        {"apps/api": (1, report("orders.test.ts", failed=True)), "apps/web": (0, report("Cart.test.tsx"))}, calls))
    assert code == 1
    assert [c[2] for c in calls] == ["apps/api", "apps/web"]
    assert calls[0][:4] == ["pnpm", "--dir", "apps/api", "exec"] and "--passWithNoTests" in calls[0]
    passed, failed, _ = parse_junit_files([out])
    assert failed == {"apps/api/src/orders.test.ts::also works"}
    assert "apps/web/src/Cart.test.tsx::works" in passed and len(passed) == 3


def test_a_package_without_a_report_is_a_crash(tmp_path, monkeypatch):
    repo = pnpm_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    code = vitest_workspace.main([str(tmp_path / "j.xml")], run=fake_vitest(
        {"apps/api": (1, None), "apps/web": (0, report("Cart.test.tsx"))}, []))
    assert code == 2  # not in the profile's ok exit codes: the run counts it as crashed


def test_all_green_exits_zero(tmp_path, monkeypatch):
    repo = pnpm_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    assert vitest_workspace.main([str(tmp_path / "j.xml")], run=fake_vitest(
        {"apps/api": (0, report("a.test.ts")), "apps/web": (0, report("b.test.tsx"))}, [])) == 0


# ---- 1. the profile ----

def test_a_pnpm_workspace_is_detected_with_its_type_check_build_and_lint(tmp_path):
    repo = pnpm_repo(tmp_path, {"typecheck": "tsc -b", "build": "pnpm -r build", "lint": "eslint .",
                                "test": "vitest"})
    write(repo / "package.json", json.dumps({"scripts": {"typecheck": "tsc -b", "build": "pnpm -r build",
                                                         "lint": "eslint .", "test": "vitest"},
                                             "devDependencies": {"vitest": "^4"}}))
    found = detect_profiles(repo)
    assert [p.name for p in found] == ["pnpm-vitest"]  # never also tried with npm
    assert found[0].build_cmds == [["pnpm", "run", "typecheck"], ["pnpm", "run", "build"]]
    assert found[0].lint_cmd == ["pnpm", "run", "lint"]
    assert found[0].test_cmd == ["{python}", "-m", "factory.vitest_workspace", "{junit}"]


def test_no_lint_script_means_no_lint_and_no_lockfile_means_a_plain_install(tmp_path):
    repo = pnpm_repo(tmp_path, {"build": "pnpm -r build"})
    (repo / "pnpm-lock.yaml").unlink()
    profile = detect_profiles(repo)[0]
    assert profile.lint_cmd == [] and profile.build_cmds == [["pnpm", "run", "build"]]
    assert install_commands(profile, repo) == [["pnpm", "install"]]
    assert install_commands(BUILTIN["pnpm-vitest"], pnpm_repo(tmp_path / "locked")) == \
        [["pnpm", "install", "--frozen-lockfile"]]


# ---- 2. services: .env, Docker Compose, the database ----

def test_env_examples_are_copied_once_and_never_overwrite(tmp_path):
    write(tmp_path / ".env.example", "A=1\n")
    write(tmp_path / "apps/api/.env.example", "DATABASE_URL=postgres://localhost/app\n")
    write(tmp_path / "apps/web/.env.example", "X=1\n")
    write(tmp_path / "apps/web/.env", "X=mine\n")
    write(tmp_path / "node_modules/pkg/.env.example", "NO=1\n")
    assert services.env_files(tmp_path) == [".env", "apps/api/.env"]
    assert (tmp_path / "apps/web/.env").read_text() == "X=mine\n"
    assert services.env_files(tmp_path) == []


def test_a_written_env_file_is_never_committed(tmp_path):
    git(tmp_path, "init", "-q")
    write(tmp_path / "apps/api/.env.example", "DATABASE_URL=postgres://localhost/app\n")
    services.env_files(tmp_path)
    assert git(tmp_path, "status", "--porcelain", "--untracked-files=all").splitlines() == ["?? apps/api/.env.example"]


def test_db_scripts_prefer_a_reset_else_migrate_then_seed(tmp_path):
    repo = pnpm_repo(tmp_path, {"db:migrate": "m", "db:seed": "s"})
    assert services.db_commands(repo, []) == [["pnpm", "run", "db:migrate"], ["pnpm", "run", "db:seed"]]
    write(repo / "package.json", json.dumps({"scripts": {"db:migrate": "m", "db:reset": "r"}}))
    assert services.db_commands(repo, []) == [["pnpm", "run", "db:reset"]]
    assert services.db_commands(repo, [["make", "db"]]) == [["make", "db"]]


def fake_run(fail: str | None = None):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        ok = fail is None or fail not in " ".join(cmd)
        return SimpleNamespace(returncode=0 if ok else 1, stdout="", stderr="" if ok else "connection refused")
    return run, calls


def test_prepare_starts_compose_then_the_database_scripts(tmp_path):
    repo = pnpm_repo(tmp_path / "repo", {"db:migrate": "m", "db:seed": "s"})
    write(repo / "compose.yaml", "services: {}\n")
    log = RunLog(tmp_path / "e.jsonl")
    run, calls = fake_run()
    record = services.prepare(repo, Settings(), log, run=run)
    assert calls == [["docker", "compose", "-f", "compose.yaml", "up", "-d", "--wait"],
                     ["pnpm", "run", "db:migrate"], ["pnpm", "run", "db:seed"]]
    assert record["compose"]["ok"] and all(d["ok"] for d in record["db"])
    assert [e["kind"] for e in log.read()] == ["services"]


def test_a_failing_db_step_stops_the_steps_after_it_and_is_logged(tmp_path):
    repo = pnpm_repo(tmp_path / "repo", {"db:migrate": "m", "db:seed": "s"})
    run, calls = fake_run(fail="db:migrate")
    record = services.prepare(repo, Settings(), RunLog(tmp_path / "e.jsonl"), run=run)
    assert calls == [["pnpm", "run", "db:migrate"]]
    assert record["db"][0]["ok"] is False and "connection refused" in record["db"][0]["tail"]


def test_services_off_runs_nothing_but_still_writes_env_files(tmp_path):
    repo = pnpm_repo(tmp_path / "repo", {"db:reset": "r"})
    write(repo / "compose.yaml", "services: {}\n")
    write(repo / ".env.example", "A=1\n")
    run, calls = fake_run()
    services.prepare(repo, Settings(services=False), RunLog(tmp_path / "e.jsonl"), run=run)
    assert calls == [] and (repo / ".env").exists()


# ---- 3. the factory's own commits, pushed to main ----

def origin_and_clone(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    git(seed, "-c", "user.name=p", "-c", "user.email=p@x", "commit", "-q", "--allow-empty", "-m", "init")
    git(seed, "push", "-q", "origin", "HEAD:main")
    return origin, seed


def test_create_run_commits_as_the_configured_factory_identity(tmp_path):
    _, seed = origin_and_clone(tmp_path)
    paths = create_run(seed, tmp_path / "runs", "r1", "shop-factory", "factory@team.dev")
    commit_all(paths.repo, "factory: f1 done")
    assert git(paths.repo, "log", "-1", "--format=%an <%ae> / %cn").strip() == \
        "shop-factory <factory@team.dev> / shop-factory"


def test_push_target_fast_forwards_main(tmp_path):
    origin, seed = origin_and_clone(tmp_path)
    paths = create_run(seed, tmp_path / "runs", "r1")
    sha = commit_all(paths.repo, "factory: f1 done")
    ok, reason, before = push_target(paths.repo, str(origin), "main")
    assert ok and reason == "" and before
    assert git(origin, "rev-parse", "main").strip() == sha


def test_push_target_never_overwrites_a_main_that_moved(tmp_path):
    origin, seed = origin_and_clone(tmp_path)
    paths = create_run(seed, tmp_path / "runs", "r1")
    commit_all(paths.repo, "factory: f1 done")
    git(seed, "-c", "user.name=p", "-c", "user.email=p@x", "commit", "-q", "--allow-empty", "-m", "someone else")
    git(seed, "push", "-q", "origin", "HEAD:main")
    moved = git(origin, "rev-parse", "main").strip()
    ok, reason, _ = push_target(paths.repo, str(origin), "main")
    assert not ok and "moved since the run started" in reason
    assert git(origin, "rev-parse", "main").strip() == moved


def session(tmp_path, repo, url, **settings):
    log = RunLog(tmp_path / "events.jsonl")
    return SimpleNamespace(settings=Settings(**settings), state=SimpleNamespace(url=url, ref=None),
                           paths=SimpleNamespace(repo=repo), log=log)


def test_push_main_only_for_a_green_suite_and_a_build_that_passes(tmp_path):
    origin, seed = origin_and_clone(tmp_path)
    paths = create_run(seed, tmp_path / "runs", "r1")
    sha = commit_all(paths.repo, "factory: f1 done")
    s = session(tmp_path, paths.repo, str(origin))
    runner._push_main(s, "no_progress", None)
    runner._push_main(s, "full_green", SimpleNamespace(status="failed"))
    assert git(origin, "rev-parse", "main").strip() != sha
    runner._push_main(s, "partial", SimpleNamespace(status="passed"))
    assert git(origin, "rev-parse", "main").strip() == sha
    events = [e for e in s.log.read() if e["kind"] == "push_main"]
    assert [e["ok"] for e in events] == [False, False, True]
    assert "verdict is no_progress" in events[0]["reason"] and "build fails" in events[1]["reason"]
    lines = delivery_lines({"push_main": {k: v for k, v in events[-1].items() if k not in ("ts", "agent", "kind")}})
    assert f"Main: pushed {sha[:7]} to main" in lines


def test_a_lint_that_fails_on_the_original_code_is_dropped(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    s = SimpleNamespace(settings=Settings(), paths=SimpleNamespace(repo=repo), log=RunLog(tmp_path / "e.jsonl"),
                        state=SimpleNamespace(profile=BUILTIN["pnpm-vitest"].model_copy(update={"lint_cmd": ["false"]})))
    runner._check_lint(s)
    assert s.state.profile.lint_cmd == [] and s.log.read()[0]["kind"] == "lint_dropped"
    s.state.profile = s.state.profile.model_copy(update={"lint_cmd": ["true"]})
    runner._check_lint(s)
    assert s.state.profile.lint_cmd == ["true"]

