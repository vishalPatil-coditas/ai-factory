"""The node-test profile: repos tested with Node's built-in runner (`node --test`), as in run 20261212-130908."""

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import node_test
from factory.stacks import BUILTIN, detect_profiles, install_commands
from factory.verifier import failed_for_right_reason, parse_junit_files, run_tests

NODE_TEST = BUILTIN["node-test"]
PASS_JS = "import { test } from 'node:test';\n\ntest('works', () => {});\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def taskflow_repo(root: Path) -> Path:
    """The layout of the run's repo: a root script that chains the folders, client and server projects."""
    write(root / "package.json", json.dumps({"scripts": {
        "test": "npm test --prefix server && npm test --prefix client && node --test .github/scripts/*.test.js"}}))
    write(root / "client/package.json", json.dumps({"scripts": {"test": "node --test test/*.test.js"}}))
    write(root / "client/package-lock.json", "{}")
    write(root / "server/package.json", json.dumps({"scripts": {"test": "node --test"}}))
    write(root / ".github/scripts/changelog.test.js", PASS_JS)
    write(root / "client/test/sidebar.test.js", PASS_JS)
    write(root / "client/test/helpers.js", "export const x = 1;\n")  # not matched by test/*.test.js
    write(root / "client/src/App.jsx", "export default 1;\n")
    write(root / "server/test/tasks.test.js", PASS_JS)
    write(root / "server/test/fixtures/db.js", "module.exports = {};\n")  # Node's **/test/** default takes it
    write(root / "server/src/app.test.js", PASS_JS)
    write(root / "server/node_modules/dep/test/x.test.js", PASS_JS)
    return root


# ---- reading the test script ----

@pytest.mark.parametrize("script, flags, patterns", [
    ("node --test", [], []),
    ("node --test test/*.test.js", [], ["test/*.test.js"]),
    ("NODE_ENV=test node --import tsx --test ./test/", ["--import", "tsx"], ["test/"]),
    ("cross-env CI=1 node --env-file=.env --test --test-concurrency 1 'src/**/*.spec.mjs'",
     ["--env-file=.env", "--test-concurrency", "1"], ["src/**/*.spec.mjs"]),
    ("node --test --test-reporter=tap --watch a.test.js", [], ["a.test.js"]),
    ("npm test --prefix server && node --test .github/scripts/*.test.js", [], [".github/scripts/*.test.js"]),
])
def test_the_script_gives_the_node_flags_and_file_patterns(script, flags, patterns):
    project = node_test.parse_script(".", script)
    assert project is not None and project.flags == flags and project.patterns == patterns


@pytest.mark.parametrize("script", ["jest", "vitest run", "node scripts/test.js", "npm test --prefix server",
                                    "node --test-reporter=tap x.js", ""])
def test_a_script_without_node_test_is_not_a_project(script):
    assert node_test.parse_script(".", script) is None
    assert not node_test.uses_node_test(script)


def test_concurrency_one_runs_files_one_at_a_time():
    assert node_test.Project(".", ["--test-concurrency=1"]).sequential
    assert node_test.Project(".", ["--test-concurrency", "1"]).sequential
    assert not node_test.Project(".", ["--test-concurrency", "4"]).sequential


# ---- which files run ----

def test_each_project_runs_its_own_files_once(tmp_path):
    repo = taskflow_repo(tmp_path)
    planned = {p.folder: files for p, files in node_test.plan(repo)}
    assert planned == {
        ".": [".github/scripts/changelog.test.js"],
        "client": ["client/test/sidebar.test.js"],
        "server": ["server/src/app.test.js", "server/test/fixtures/db.js", "server/test/tasks.test.js"],
    }


def test_root_defaults_skip_folders_that_are_projects_and_node_modules(tmp_path):
    write(tmp_path / "package.json", json.dumps({"scripts": {"test": "node --test"}}))
    write(tmp_path / "api/package.json", json.dumps({"scripts": {"test": "node --test"}}))
    write(tmp_path / "api/a.test.js", PASS_JS)
    write(tmp_path / "lib/b.test.mjs", PASS_JS)
    write(tmp_path / "node_modules/x/c.test.js", PASS_JS)
    write(tmp_path / ".cache/d.test.js", PASS_JS)
    planned = {p.folder: files for p, files in node_test.plan(tmp_path)}
    assert planned == {".": ["lib/b.test.mjs"], "api": ["api/a.test.js"]}


def test_brace_patterns_and_npm_workspaces(tmp_path):
    write(tmp_path / "package.json", json.dumps({"workspaces": ["packages/*"], "scripts": {"test": "npm test -ws"}}))
    write(tmp_path / "packages/core/package.json",
          json.dumps({"scripts": {"test": "node --test 'src/**/*.test.{js,mjs}'"}}))
    write(tmp_path / "packages/core/src/a.test.js", PASS_JS)
    write(tmp_path / "packages/core/src/deep/b.test.mjs", PASS_JS)
    planned = {p.folder: files for p, files in node_test.plan(tmp_path)}
    assert planned == {"packages/core": ["packages/core/src/a.test.js", "packages/core/src/deep/b.test.mjs"]}


# ---- the profile ----

def test_the_run_repo_is_detected_with_one_install_per_folder(tmp_path):
    repo = taskflow_repo(tmp_path)
    found = detect_profiles(repo)
    assert [p.name for p in found] == ["node-test"]
    assert found[0].test_cmd == ["{python}", "-m", "factory.node_test", "{junit}"]
    assert install_commands(found[0], repo) == [
        ["npm", "install"],  # no root lockfile
        ["npm", "ci", "--prefix", "client"],
        ["npm", "install", "--prefix", "server"],
    ]


def test_folders_without_a_root_package_json_are_detected_too(tmp_path):
    write(tmp_path / "server/package.json", json.dumps({"scripts": {"test": "node --test"}}))
    found = detect_profiles(tmp_path)
    assert [p.name for p in found] == ["node-test"]
    assert found[0].install_cmds == [["npm", "install", "--prefix", "server"]]


def test_a_jest_repo_is_not_a_node_test_repo(tmp_path):
    write(tmp_path / "package.json", json.dumps({"scripts": {"test": "jest"}, "devDependencies": {"jest": "^29"}}))
    assert [p.name for p in detect_profiles(tmp_path)] == ["node-jest"]


def test_assertion_and_missing_module_failures_are_the_right_reason():
    assert failed_for_right_reason("AssertionError: Expected values to be strictly equal", NODE_TEST)
    assert failed_for_right_reason(
        "testCodeFailure: test failed\nError [ERR_MODULE_NOT_FOUND]: Cannot find module '/r/src/pie.js'", NODE_TEST)
    assert failed_for_right_reason(
        "testCodeFailure: test failed\nSyntaxError: The requested module '../src/a.js' does not provide an export "
        "named 'pie'", NODE_TEST)
    assert not failed_for_right_reason("ReferenceError: require is not defined in ES module scope", NODE_TEST)
    assert not failed_for_right_reason("testCodeFailure: test failed\nSyntaxError: Unexpected token '}'", NODE_TEST)


def test_skips_written_as_options_are_caught():
    import re
    for line in ("test('x', { skip: true }, () => {})", "it.skip('x', () => {})", "test('x', { todo: 'later' })"):
        assert re.search(NODE_TEST.skip_pattern, line), line
    assert not re.search(NODE_TEST.skip_pattern, "test('skips nothing', () => {})")


# ---- the run (a fake node) ----

def _report(*cases: str) -> str:
    return f'<?xml version="1.0"?>\n<testsuites>{"".join(cases)}</testsuites>'


def fake_node(results: dict[str, tuple[int, str | None]], calls: list):
    """results: file (as node is given it, in its folder) -> (exit code, report xml or None)."""
    def run(cmd, cwd, env, timeout, **kw):
        calls.append((cmd, Path(cwd)))
        code, xml = results[cmd[-1]]
        if xml is not None:
            out = next(a for a in cmd if a.startswith("--test-reporter-destination=") and not a.endswith("=stdout"))
            Path(out.split("=", 1)[1]).write_text(xml, encoding="utf-8")
        return SimpleNamespace(returncode=code, stdout=f"ran {cmd[-1]}\n")
    return run


def test_ids_name_the_file_from_the_repo_root(tmp_path, monkeypatch):
    repo = taskflow_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    calls: list = []
    out = tmp_path / "junit.xml"
    code = node_test.main([str(out)], run=fake_node({
        ".github/scripts/changelog.test.js": (0, _report('<testcase name="notes" classname="test"/>')),
        "test/sidebar.test.js": (1, _report(
            '<testsuite name="Sidebar"><testcase name="orders links" classname="test">'
            '<failure type="testCodeFailure" message="1 == 2">cause: AssertionError [ERR_ASSERTION]: 1 == 2'
            '</failure></testcase></testsuite>')),
        "src/app.test.js": (0, _report('<testcase name="boots" classname="test"/>')),
        "test/fixtures/db.js": (0, _report()),
        "test/tasks.test.js": (1, _report(
            '<testcase name="test/tasks.test.js" classname="test">'
            '<failure type="testCodeFailure" message="test failed">test failed</failure></testcase>')),
    }, calls))
    assert code == 1
    assert {(c[-1], cwd.name) for c, cwd in calls} >= {("test/sidebar.test.js", "client"), ("test/tasks.test.js", "server")}
    assert all("--test" in c and "--test-reporter=junit" in c for c, _ in calls)
    passed, failed, failures = parse_junit_files([out])
    assert passed == {".github/scripts/changelog.test.js::notes", "server/src/app.test.js::boots"}
    assert failed == {"client/test/sidebar.test.js Sidebar::orders links",
                      "server/test/tasks.test.js::server/test/tasks.test.js"}  # a load failure names the file
    assert failures["client/test/sidebar.test.js Sidebar::orders links"].startswith("AssertionError")


def test_a_file_without_a_report_is_a_crash(tmp_path, monkeypatch):
    write(tmp_path / "package.json", json.dumps({"scripts": {"test": "node --test"}}))
    write(tmp_path / "a.test.js", PASS_JS)
    monkeypatch.chdir(tmp_path)
    assert node_test.main([str(tmp_path / "j.xml")], run=fake_node({"a.test.js": (1, None)}, [])) == 2


def test_no_test_files_is_an_empty_green_report(tmp_path, monkeypatch):
    write(tmp_path / "package.json", json.dumps({"scripts": {"test": "node --test"}}))
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "j.xml"
    assert node_test.main([str(out)], run=fake_node({}, [])) == 0
    assert parse_junit_files([out])[:2] == (set(), set())


# ---- the run (real node) ----

def _node_bin() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    mise = Path(os.path.expanduser("~/.local/share/mise/installs/node"))
    return next((str(p) for p in sorted(mise.glob("*/bin/node"), reverse=True)), None) if mise.is_dir() else None


def test_real_node_new_tests_fail_for_the_right_reason(tmp_path, monkeypatch):
    node = _node_bin()
    if node is None:
        pytest.skip("node is not installed")
    monkeypatch.setenv("PATH", f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    repo = tmp_path / "repo"
    write(repo / "package.json", json.dumps({"scripts": {"test": "npm test --prefix server"}}))
    write(repo / "server/package.json", json.dumps({"type": "module", "scripts": {"test": "node --test"}}))
    write(repo / "server/src/sum.js", "export const sum = (a, b) => a + b;\n")
    write(repo / "server/test/sum.test.js",
          "import { test } from 'node:test';\nimport assert from 'node:assert/strict';\n"
          "import { sum } from '../src/sum.js';\n\ntest('adds', () => assert.equal(sum(1, 2), 3));\n"
          "test('adds three', () => assert.equal(sum(1, 2, 3), 6));\n")
    write(repo / "server/test/factory_pie.test.js",
          "import { test } from 'node:test';\nimport { pie } from '../src/pie.js';\n\ntest('pie', () => pie());\n")
    profile = detect_profiles(repo)[0]
    assert profile.name == "node-test"
    result = run_tests(repo, profile, tmp_path / "junit" / "junit.xml", timeout_s=120)
    assert not result.crashed, result.output
    assert result.passed == {"server/test/sum.test.js::adds"}
    assert result.failed == {"server/test/sum.test.js::adds three",
                             "server/test/factory_pie.test.js::server/test/factory_pie.test.js"}
    for test_id in result.failed:
        assert failed_for_right_reason(result.failures[test_id], profile), result.failures[test_id]
    assert "Cannot find module" in result.failures["server/test/factory_pie.test.js::server/test/factory_pie.test.js"]
