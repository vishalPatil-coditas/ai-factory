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
        "python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
        "rust-cargo", "ruby-rspec",
    }
    assert DETECT_ORDER == [
        "node-vitest", "node-jest", "java-maven", "java-gradle", "go", "dotnet", "rust-cargo", "ruby-rspec",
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
