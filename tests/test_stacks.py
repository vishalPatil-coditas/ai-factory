import json
import sys
from pathlib import Path

import pytest

from factory import stacks
from factory.errors import FactoryError
from factory.stacks import (
    BUILTIN,
    DETECT_ORDER,
    count_test_decls,
    detect_profiles,
    get_profile,
    install_commands,
    is_artifact,
    is_protected_path,
    is_test_path,
    render_cmd,
    render_env,
    with_test_cmd,
)


def _names(repo: Path) -> list[str]:
    return [p.name for p in detect_profiles(repo)]


def _package_json(repo: Path, **fields) -> None:
    (repo / "package.json").write_text(json.dumps(fields), encoding="utf-8")


def test_builtin_keys_and_detect_order():
    assert set(BUILTIN) == {
        "pnpm-vitest", "python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
        "rust-cargo", "ruby-rspec",
    }
    assert DETECT_ORDER == [
        "pnpm-vitest", "node-vitest", "node-jest", "java-maven", "java-gradle", "go", "dotnet", "rust-cargo", "ruby-rspec",
        "python-pytest",
    ]
    assert all(name == profile.name for name, profile in BUILTIN.items())


def test_detect_python(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    assert _names(tmp_path) == ["python-pytest"]


def test_detect_jest_vs_vitest(tmp_path):
    _package_json(tmp_path, devDependencies={"jest": "^29"})
    assert _names(tmp_path) == ["node-jest"]
    _package_json(tmp_path, devDependencies={"vitest": "^1"})
    assert _names(tmp_path) == ["node-vitest"]
    _package_json(tmp_path, scripts={"test": "vitest run"})
    assert _names(tmp_path) == ["node-vitest"]
    _package_json(tmp_path, dependencies={"left-pad": "1"})
    assert _names(tmp_path) == []  # package.json without a known runner: no node profile


def test_detect_unreadable_package_json_gives_no_node_profile(tmp_path):
    (tmp_path / "package.json").write_text("{not json", encoding="utf-8")
    assert _names(tmp_path) == []


def test_detect_order_node_before_python(tmp_path):
    _package_json(tmp_path, devDependencies={"jest": "^29"})
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    assert _names(tmp_path) == ["node-jest", "python-pytest"]


def test_detect_other_markers(tmp_path):
    for marker, expected in [
        ("pom.xml", "java-maven"), ("build.gradle.kts", "java-gradle"), ("go.mod", "go"),
        ("App.csproj", "dotnet"), ("Cargo.toml", "rust-cargo"), ("Gemfile", "ruby-rspec"),
    ]:
        repo = tmp_path / expected
        repo.mkdir()
        (repo / marker).write_text("", encoding="utf-8")
        assert _names(repo) == [expected]


def test_detect_none(tmp_path):
    assert detect_profiles(tmp_path) == []


def test_get_profile_unknown_raises():
    with pytest.raises(FactoryError, match="python-pytest") as exc:
        get_profile("cobol")
    assert "node-jest" in str(exc.value)
    assert get_profile("go").name == "go"


def test_render_cmd_substitutes_junit_with_spaces(tmp_path):
    junit = tmp_path / "my reports" / "junit.xml"
    cmd = render_cmd(get_profile("python-pytest").test_cmd, junit, junit.parent, "C:/Py Thon/python.exe")
    assert cmd[0] == "C:/Py Thon/python.exe"
    assert cmd[-1] == f"--junitxml={junit}"  # one argv item although the path has a space
    assert len(cmd) == len(get_profile("python-pytest").test_cmd)


def test_render_cmd_junit_dir(tmp_path):
    assert render_cmd(["x", "--out={junit_dir}"], tmp_path / "j.xml", tmp_path, "py") == ["x", f"--out={tmp_path}"]


def test_render_env(tmp_path):
    junit = tmp_path / "junit.xml"
    env = render_env(get_profile("node-jest").test_env, junit, tmp_path, "py")
    assert env == {
        "JEST_JUNIT_OUTPUT_FILE": str(junit),
        "JEST_JUNIT_REPORT_TEST_SUITE_ERRORS": "true",
        "JEST_JUNIT_CLASSNAME": "{filepath} {classname}",  # jest-junit's own placeholders pass through
    }


def test_node_ts_errors_pattern_needs_error_prefix_on_every_code():
    import re

    from factory.stacks import _NODE_TS_ERRORS

    for code in ("2305", "2307", "2339", "2304", "2551", "2724"):
        assert re.search(_NODE_TS_ERRORS, f"a.ts:1:1 - error TS{code}: nope"), code
        assert not re.search(_NODE_TS_ERRORS, f"mentions TS{code} in prose"), code


def test_gradle_wrapper_swapped_on_windows(monkeypatch, tmp_path):
    tokens = get_profile("java-gradle").test_cmd
    assert tokens[:3] == ["./gradlew", "cleanTest", "test"]
    monkeypatch.setattr(sys, "platform", "win32")
    assert render_cmd(tokens, tmp_path / "j.xml", tmp_path, "py")[0] == "gradlew.bat"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert render_cmd(tokens, tmp_path / "j.xml", tmp_path, "py")[0] == "./gradlew"


def test_install_commands_npm_ci_with_lockfile(tmp_path):
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    assert install_commands(get_profile("node-jest"), tmp_path) == [
        ["npm", "ci"], ["npm", "install", "--no-save", "jest-junit"],
    ]


def test_install_commands_npm_ci_without_lockfile(tmp_path):
    assert install_commands(get_profile("node-jest"), tmp_path) == [
        ["npm", "install"], ["npm", "install", "--no-save", "jest-junit"],
    ]
    assert install_commands(get_profile("node-vitest"), tmp_path) == [["npm", "install"]]


def test_install_commands_python_is_empty(tmp_path):
    assert install_commands(get_profile("python-pytest"), tmp_path) == []


def test_is_test_path_per_profile():
    jest, py = get_profile("node-jest"), get_profile("python-pytest")
    assert is_test_path(jest, "src/a.test.ts")
    assert is_test_path(jest, "src\\a.spec.js")
    assert is_test_path(jest, "src/__tests__/helper.ts")
    assert not is_test_path(jest, "src/a.ts")
    assert is_test_path(py, "tests/x.py")
    assert is_test_path(py, "pkg/test_calc.py")
    assert is_test_path(py, "pkg/calc_test.py")
    assert not is_test_path(py, "calc.py")
    assert is_test_path(get_profile("go"), "pkg/a_test.go")
    assert is_test_path(get_profile("java-maven"), "src/test/java/FooTest.java")
    assert not is_test_path(get_profile("java-maven"), "src/main/java/Foo.java")


def _path_rules(globs: list[str], dirs: list[str]):
    return get_profile("node-jest").model_copy(update={"test_globs": globs, "test_dirs": dirs})


def test_double_star_glob_also_matches_files_directly_in_the_folder():
    # The rules a model guessed for TaskFlow (run 20261211-195520): fnmatch alone
    # rejected server/test/x.test.js, and every feature failed.
    profile = _path_rules(["server/test/**/*.test.js", "client/test/**/*.test.js"], [])
    assert is_test_path(profile, "server/test/taskDuplicate.factory.test.js")
    assert is_test_path(profile, "server/test/api/deep/x.test.js")
    assert is_test_path(profile, "client/test/x.test.js")
    assert not is_test_path(profile, "server/src/x.test.js")
    assert not is_test_path(profile, "server/test/x.js")


def test_double_star_glob_at_the_start_matches_files_at_the_root():
    profile = _path_rules(["**/test/**/*.test.js"], [])
    assert is_test_path(profile, "test/a.test.js")
    assert is_test_path(profile, "pkg/test/a.test.js")
    assert is_test_path(profile, "pkg/test/sub/a.test.js")
    assert not is_test_path(profile, "pkg/src/a.test.js")


def test_test_dir_with_a_slash_matches_the_leading_folders():
    profile = _path_rules([], ["server/test", ".github/scripts", "packages/*/test"])
    assert is_test_path(profile, "server/test/helper.js")
    assert is_test_path(profile, "server/test/fixtures/data.js")
    assert is_test_path(profile, ".github/scripts/check.js")
    assert is_test_path(profile, "packages/api/test/helper.js")
    assert not is_test_path(profile, "server/src/test.js")
    assert not is_test_path(profile, "other/server/test/helper.js")
    assert not is_test_path(profile, "server/testing/helper.js")


def test_test_dir_without_a_slash_still_matches_any_folder_name():
    profile = _path_rules([], ["test"])
    assert is_test_path(profile, "server/test/helper.js")
    assert is_test_path(profile, "test/helper.js")
    assert not is_test_path(profile, "server/src/helper.js")


def test_is_protected_path_config():
    assert is_protected_path(get_profile("node-jest"), "jest.config.js")
    assert is_protected_path(get_profile("node-jest"), "sub/jest.config.ts")
    assert is_protected_path(get_profile("python-pytest"), "conftest.py")
    assert is_protected_path(get_profile("python-pytest"), "pkg/tests/helper.py")  # a test path counts
    assert not is_protected_path(get_profile("python-pytest"), "calc.py")
    assert not is_protected_path(get_profile("node-jest"), "package.json")


def test_is_artifact():
    jest, py = get_profile("node-jest"), get_profile("python-pytest")
    assert is_artifact(jest, "node_modules/x/y.js")
    assert is_artifact(jest, "coverage/lcov.info")
    assert not is_artifact(jest, "src/a.ts")
    assert is_artifact(py, "a/__pycache__/b.pyc")
    assert is_artifact(jest, "a/__pycache__/b.pyc")  # interpreter byproducts count for every profile
    assert is_artifact(py, "x.pyo")


def test_count_test_decls():
    py = "def test_a():\n    pass\n\nasync def test_b():\n    pass\n\ndef helper():\n    pass\n"
    assert count_test_decls(get_profile("python-pytest"), py) == 2
    js = "describe('x', () => {\n  it('a', () => {});\n  test('b', () => {});\n  re.test('c');\n});\n"
    assert count_test_decls(get_profile("node-jest"), js) == 2
    java = "class T {\n  @Test void a() {}\n  @Test\n  void b() {}\n  @Test public void c() {}\n}\n"
    assert count_test_decls(get_profile("java-maven"), java) == 3
    assert count_test_decls(get_profile("go"), "func TestA(t *testing.T) {}\nfunc helper() {}\nfunc TestB(t *testing.T) {}\n") == 2


def test_with_test_cmd_overrides_only_cmd():
    base = get_profile("python-pytest")
    new = with_test_cmd(base, ["make", "test"])
    assert new.test_cmd == ["make", "test"]
    assert new.model_copy(update={"test_cmd": base.test_cmd}) == base
    assert base.test_cmd[0] == "{python}"  # the builtin is untouched


def test_pinned_profile_values():
    py = get_profile("python-pytest")
    assert py.test_cmd == ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml={junit}"]
    assert (py.ok_exit_codes, py.empty_exit_codes) == ([0, 1], [5])
    assert py.test_dirs == ["tests", "test", "testing"]
    jest = get_profile("node-jest")
    assert jest.test_cmd == [
        "npx", "jest", "--ci", "--passWithNoTests", "--reporters=default", "--reporters=jest-junit",
    ]
    assert get_profile("node-vitest").test_cmd == [
        "npx", "vitest", "run", "--passWithNoTests", "--reporter=junit", "--outputFile={junit}",
    ]
    assert get_profile("java-maven").junit_glob == "target/surefire-reports/TEST-*.xml"
    assert get_profile("java-gradle").junit_glob == "build/test-results/test/*.xml"


def test_every_profile_patterns_compile_and_skip_scan_works():
    import re

    for profile in BUILTIN.values():
        re.compile(profile.skip_pattern)
        re.compile(profile.test_decl)
        for pattern in [*profile.right_reason, *profile.compile_error, *profile.symbol_patterns]:
            re.compile(pattern)
    assert re.search(get_profile("python-pytest").skip_pattern, "+@pytest.mark.skip")
    assert re.search(get_profile("node-jest").skip_pattern, "+  it.skip('x', () => {})")
    assert re.search(get_profile("java-maven").skip_pattern, "+  @Disabled")
    assert not re.search(get_profile("python-pytest").skip_pattern, "+def test_a(): pass")


def test_right_reason_matches_python_trial_cases():
    import re

    patterns = get_profile("python-pytest").right_reason

    def ok(detail: str) -> bool:
        return any(re.search(p, detail) for p in patterns)

    assert ok("AttributeError: module 'x' has no attribute 'y'")
    assert ok("builtins.ImportError: cannot import name")
    assert ok("Failed: DID NOT RAISE <class 'KeyError'>")
    assert ok("TypeError: f() got an unexpected keyword argument 'k'")
    assert not ok("TypeError: unsupported operand type(s)")
    assert not ok("ZeroDivisionError: division by zero")


def test_compile_error_patterns():
    import re

    jest = get_profile("node-jest").compile_error
    assert any(re.search(p, "src/a.test.ts(3,5): error TS2339: Property 'x' does not exist") for p in jest)
    maven = get_profile("java-maven").compile_error
    assert any(re.search(p, "error: cannot find symbol") for p in maven)
    assert any(re.search(p, "error: package com.x does not exist") for p in maven)


def test_symbol_patterns_group_one_is_the_line():
    import re

    patterns = get_profile("node-jest").symbol_patterns
    line = "export async function pluck(items, key) {"
    groups = [m.group(1) for p in patterns if (m := re.match(p, line))]
    assert groups and groups[0].startswith("export async function pluck")
    assert stacks.BUILTIN["python-pytest"].symbol_patterns == []  # Python keeps the ast index


# ---- build_command (the end-of-run build check) ----

def test_build_command_node_runs_the_build_script_when_there_is_one(tmp_path):
    _package_json(tmp_path, scripts={"build": "tsc -p .", "test": "jest"})
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    for name in ("node-jest", "node-vitest"):
        assert stacks.build_command(get_profile(name), tmp_path) == ["npm", "run", "build"]


def test_build_command_node_falls_back_to_tsc_with_a_tsconfig(tmp_path):
    _package_json(tmp_path, scripts={"test": "jest"})
    (tmp_path / "tsconfig.json").write_text("{}", encoding="utf-8")
    assert stacks.build_command(get_profile("node-jest"), tmp_path) == ["npx", "tsc", "--noEmit"]
    _package_json(tmp_path, scripts={"build": "  "})  # an empty build script is no build script
    assert stacks.build_command(get_profile("node-jest"), tmp_path) == ["npx", "tsc", "--noEmit"]


def test_build_command_node_without_a_build_is_none(tmp_path):
    _package_json(tmp_path, scripts={"test": "jest"})
    assert stacks.build_command(get_profile("node-jest"), tmp_path) is None
    (tmp_path / "package.json").write_text("not json", encoding="utf-8")
    assert stacks.build_command(get_profile("node-vitest"), tmp_path) is None


def test_build_command_python_compiles_with_the_given_or_pinned_interpreter(tmp_path):
    exclude = r"(\.venv|venv|node_modules|\.git|site-packages)"
    expected = [sys.executable, "-m", "compileall", "-q", "-x", exclude, "."]
    assert stacks.build_command(get_profile("python-pytest"), tmp_path) == expected  # {python} in the test command
    assert stacks.build_command(get_profile("python-pytest"), tmp_path, python="/opt/py/bin/python")[0] == "/opt/py/bin/python"
    pinned = get_profile("python-pytest").model_copy(update={"test_cmd": ["/run/.venv/bin/python", "-m", "pytest"]})
    assert stacks.build_command(pinned, tmp_path)[:3] == ["/run/.venv/bin/python", "-m", "compileall"]


def test_build_command_gradle_uses_the_wrapper_when_there_is_one(tmp_path, monkeypatch):
    gradle = get_profile("java-gradle")
    assert stacks.build_command(gradle, tmp_path) == ["gradle", "build", "-x", "test"]
    (tmp_path / "gradlew").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(stacks.sys, "platform", "linux")
    assert stacks.build_command(gradle, tmp_path) == ["./gradlew", "build", "-x", "test"]
    monkeypatch.setattr(stacks.sys, "platform", "win32")
    assert stacks.build_command(gradle, tmp_path) == ["gradlew.bat", "build", "-x", "test"]


def test_build_command_maven_and_unknown_stacks(tmp_path):
    assert stacks.build_command(get_profile("java-maven"), tmp_path) == ["mvn", "-q", "-DskipTests", "package"]
    for name in ("go", "dotnet", "rust-cargo", "ruby-rspec"):
        assert stacks.build_command(get_profile(name), tmp_path) is None


def _package(folder: Path, deps: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps({"devDependencies": deps}), encoding="utf-8")


def test_nested_node_profile_from_first_level_folders(tmp_path):
    _package(tmp_path / "frontend", {"vitest": "^3"})
    _package(tmp_path / "server", {"vitest": "^3"})
    _package(tmp_path / "node_modules" / "x", {"jest": "^29"})  # never looked at
    profile = stacks.nested_node_profile(tmp_path)
    assert profile is not None and profile.name == "node-vitest" and profile.install_cmds == []
    assert stacks.BUILTIN["node-vitest"].install_cmds == [["npm", "ci"]]  # the built-in profile is unchanged
    assert stacks.is_test_path(profile, "frontend/src/a.factory.test.jsx")
    assert not stacks.is_test_path(profile, "frontend/src/hooks/queries/useLatestBlogs.js")  # generic glob *test* did


def test_nested_node_profile_prefers_the_detect_order_and_needs_a_runner(tmp_path):
    _package(tmp_path / "api", {"jest": "^29"})
    _package(tmp_path / "web", {"vitest": "^3"})
    assert stacks.nested_node_profile(tmp_path).name == "node-vitest"
    other = tmp_path / "other"
    _package(other / "web", {"react": "^18"})  # a Node project without a known test runner
    assert stacks.nested_node_profile(other) is None


def test_nested_node_profile_is_none_with_a_root_package_json(tmp_path):
    _package(tmp_path, {"vitest": "^3"})
    _package(tmp_path / "frontend", {"vitest": "^3"})
    assert stacks.nested_node_profile(tmp_path) is None


# ---- find_build_cmds: the build the repo itself declares, whatever the stack ----


def _files_in(repo: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    return repo


_BUILD_SCRIPT = json.dumps({"scripts": {"build": "vite build"}})


@pytest.mark.parametrize("files, expected", [
    ({"package.json": _BUILD_SCRIPT}, ["npm", "run", "build"]),
    ({"package.json": "{}", "tsconfig.json": "{}"}, ["npx", "tsc", "--noEmit"]),
    ({"pom.xml": "<project/>"}, ["mvn", "-q", "-DskipTests", "package"]),
    ({"build.gradle": ""}, ["gradle", "build", "-x", "test"]),
    ({"go.mod": "module x"}, ["go", "build", "./..."]),
    ({"Cargo.toml": "[package]"}, ["cargo", "build"]),
    ({"App.sln": ""}, ["dotnet", "build"]),
    ({"Makefile": "test:\n\tgo test\nbuild:\n\tgo build\n"}, ["make", "build"]),
])
def test_find_build_cmds_at_the_root(tmp_path, files, expected):
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [expected]


def test_find_build_cmds_python_project_is_a_syntax_check(tmp_path):
    [cmd] = stacks.find_build_cmds(_files_in(tmp_path, {"pyproject.toml": ""}), python="/py")
    assert cmd[:4] == ["/py", "-m", "compileall", "-q"] and cmd[-1] == "."


def test_find_build_cmds_prefers_the_project_build_script(tmp_path):
    files = {"package.json": _BUILD_SCRIPT, "tsconfig.json": "{}", "Makefile": "build:\n\tx\n"}
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [["npm", "run", "build"]]


def test_find_build_cmds_ignores_a_makefile_without_a_build_target_and_a_package_without_a_build(tmp_path):
    assert stacks.find_build_cmds(_files_in(tmp_path, {"Makefile": "test:\n\tx\n", "package.json": "{}"})) == []


def test_find_build_cmds_builds_each_project_folder_when_the_root_has_no_build(tmp_path):
    # Kalamio: frontend/ and server/ with their own package.json, nothing at the root
    files = {"frontend/package.json": _BUILD_SCRIPT, "server/package.json": "{}", "api/go.mod": "module a",
             "svc/pom.xml": "<project/>", ".github/package.json": _BUILD_SCRIPT,
             "node_modules/x/package.json": _BUILD_SCRIPT, "docs/Makefile": "build:\n\tx\n"}
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [
        ["go", "-C", "api", "build", "./..."],
        ["npm", "run", "build", "--prefix", "frontend"],
        ["mvn", "-q", "-DskipTests", "package", "-f", "svc/pom.xml"],
    ]


def test_find_build_cmds_folder_flags_for_each_tool(tmp_path):
    files = {"a/Cargo.toml": "", "b/App.csproj": "", "c/Makefile": "build:\n\tx\n", "d/tsconfig.json": "{}"}
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [
        ["cargo", "build", "--manifest-path", "a/Cargo.toml"],
        ["dotnet", "build", "b"],
        ["make", "-C", "c", "build"],
        ["npx", "tsc", "--noEmit", "-p", "d"],
    ]


def test_find_build_cmds_caps_the_number_of_folders(tmp_path):
    files = {f"p{i}/go.mod": "module p" for i in range(stacks.MAX_BUILD_FOLDERS + 2)}
    assert len(stacks.find_build_cmds(_files_in(tmp_path, files))) == stacks.MAX_BUILD_FOLDERS


def test_find_build_cmds_root_build_wins_over_folders(tmp_path):
    # TaskFlow: the root build script builds client/
    files = {"package.json": json.dumps({"scripts": {"build": "npm run build --prefix client"}}),
             "client/package.json": _BUILD_SCRIPT}
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [["npm", "run", "build"]]


def test_find_build_cmds_gradle_wrapper_in_a_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(stacks.sys, "platform", "linux")
    files = {"svc/build.gradle": "", "svc/gradlew": ""}
    assert stacks.find_build_cmds(_files_in(tmp_path, files)) == [["svc/gradlew", "build", "-x", "test", "-p", "svc"]]
    monkeypatch.setattr(stacks.sys, "platform", "win32")
    assert stacks.find_build_cmds(tmp_path) == [["svc\\gradlew.bat", "build", "-x", "test", "-p", "svc"]]


def test_build_commands_order_profile_then_repo_then_stack(tmp_path):
    py = get_profile("python-pytest")
    assert stacks.build_commands(py, tmp_path, python="/py")[0][:3] == ["/py", "-m", "compileall"]  # the stack's
    _files_in(tmp_path, {"Makefile": "build:\n\tx\n"})
    assert stacks.build_commands(py, tmp_path) == [["make", "build"]]  # the repo's own build
    own = py.model_copy(update={"build_cmds": [["{python}", "build.py"], []]})
    assert stacks.build_commands(own, tmp_path, python="/py") == [["/py", "build.py"]]  # the profile's
    assert stacks.build_commands(get_profile("go"), tmp_path.parent / "nothing-here") == []


def test_a_saved_spec_is_protected_but_is_not_a_test_file():
    """`*.spec.*` is a test glob of the JavaScript profiles; the run's saved plan (docs/specs/<run id>.spec.md) is not
    a test, and no profile lets the Coder rewrite it."""
    for name in ("python-pytest", "pnpm-vitest"):
        assert is_protected_path(BUILTIN[name], "docs/specs/r1.spec.md")
        assert not is_test_path(BUILTIN[name], "docs/specs/r1.spec.md")
    assert is_test_path(BUILTIN["pnpm-vitest"], "src/cart.spec.ts")
