"""Stack profiles: everything the factory needs to know about one language and test runner.

A profile says how to detect a stack, install its dependencies, run its tests with JUnit XML
output, which files are tests or runner config (protected), which added lines disable a test,
and which failures mean "the feature is missing" rather than "the test is broken".
Commands and report paths come from docs/BUILD-GUIDE.md section 3.12; profiles other
than python-pytest and the Node ones are unproven.
"""

import fnmatch
import json
import re
import sys
from pathlib import Path, PurePosixPath

from pydantic import BaseModel

from factory import node_test
from factory.errors import FactoryError


class StackProfile(BaseModel):
    name: str
    detect: list[str]  # root-level glob patterns, e.g. ["package.json"]
    install_cmds: list[list[str]] = []
    test_cmd: list[str]  # tokens may contain {python} {junit} {junit_dir}
    test_env: dict[str, str] = {}  # values may contain the same placeholders
    junit_glob: str | None = None  # repo-relative glob when the runner picks its own report paths
    ok_exit_codes: list[int] = [0, 1]
    empty_exit_codes: list[int] = []
    test_globs: list[str]  # fnmatch on repo-relative posix paths
    test_dirs: list[str]  # any file under these dir names is a test file
    protected_files: list[str] = []  # fnmatch on basenames (runner config)
    skip_pattern: str  # regex on added lines
    right_reason: list[str]  # regexes on a failure's "<Type>: <message>" detail
    wrong_reason: list[str] = []  # regexes on the same detail that mean "the test is broken"; checked first
    compile_error: list[str] = []  # regexes on crash output lines
    test_decl: str  # regex counting test cases in a source file
    source_exts: list[str]
    symbol_patterns: list[str] = []  # regexes for the non-Python symbol index (group 1 = symbol line)
    excludes: list[str] = []  # build artefacts for .git/info/exclude
    # commands that build the code without running the tests, each an argv list ({python} allowed). Empty: the
    # factory looks for them in the repo (find_build_cmds). A run keeps only those that build the original code.
    build_cmds: list[list[str]] = []
    test_writer_hints: str = ""
    lint_cmd: list[str] = []


_NODE_TEST_GLOBS = [f"*.{kind}.{ext}" for kind in ("test", "spec") for ext in ("js", "jsx", "ts", "tsx", "mjs", "cjs")]
_NODE_TEST_DIRS = ["__tests__", "tests", "test", "testing"]
_NODE_PROTECTED = ["jest.config.*", "jest.setup.*", "vitest.config.*", "vitest.workspace.*", "vitest.setup.*"]
_NODE_SKIP = r"\.skip\(|\bxit\(|\bxdescribe\(|\bxtest\(|\.todo\(|\.only\("
_NODE_RIGHT_REASON = [
    r"is not a function",
    r"is not a constructor",
    r"Cannot find module",
    r"is not defined",
    r"Property '\w+' does not exist",
    r"AssertionError",
    r"expect\(",
    # ts-jest type-checks: a missing export, name, argument or option is a compile error
    r"has no exported member",
    r"error TS(?:2304|2305|2307|2339|2353|2551|2554|2614|2724)\b",
]
_NODE_TEST_DECL = r"(?<![\w.$])(?:it|test)(?:\.only)?\s*\("
_NODE_SYMBOLS = [
    r"^\s*((?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+\w+[^{;=]*)",
    r"^\s*((?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+\w+[^{;=]*)",
    r"^\s*((?:export\s+)?type\s+\w+)",
    r"^\s*(export\s+(?:const|let|var)\s+\w+)",
]
_NODE_EXCLUDES = ["node_modules/", "coverage/", "dist/"]
_NODE_TS_ERRORS = r"error TS(?:2305|2307|2339|2304|2551|2724)"
_NODE_HINTS = (
    "Follow the repo's own test layout and naming. Name each new test file with a factory_ prefix, "
    "e.g. factory_pluck.test.ts. Import the code under test the way the existing tests do; in TypeScript "
    "a missing export is a compile error, so reference new symbols only where the existing tests show "
    "how to import them."
)

_JAVA_SYMBOLS = [
    r"^\s*((?:public|protected|private)?\s*(?:abstract\s+|final\s+)?(?:class|interface|enum|record)\s+\w+[^{]*)",
    r"^\s*((?:public|protected)\s+(?:static\s+)?[\w<>\[\],.? ]+\s+\w+\([^)]*\))",
]
_JAVA_RIGHT_REASON = [
    r"cannot find symbol",
    r"NoSuchMethod(?:Error|Exception)",
    r"AssertionFailedError",
    r"ComparisonFailure",
    r"AssertionError",
    r"UnsupportedOperationException|NotImplementedException",
]
_JAVA_COMPILE = [r"cannot find symbol|package \S+ does not exist"]
_JAVA_HINTS = (
    "Follow the repo's own test layout and naming (src/test/java, JUnit as used by the existing tests). "
    "Name each new test class with a Factory prefix, e.g. FactoryPluckTest.java. A missing symbol is a "
    "compile error; reference only the new symbols the feature asks for."
)
_JAVA_SKIP = r"@Disabled|@Ignore|assume(?:True|False)\(|<skip>|skipTests"
_JAVA_DECL = r"@(?:Test|ParameterizedTest|RepeatedTest)\b"
_JAVA_TEST_GLOBS = ["*Test.java", "*Tests.java", "*IT.java", "*Test.kt", "*Tests.kt"]
_JAVA_SOURCE_EXTS = [".java", ".kt"]

BUILTIN: dict[str, StackProfile] = {
    "python-pytest": StackProfile(
        name="python-pytest",
        detect=["pyproject.toml", "setup.py", "pytest.ini", "requirements*.txt"],
        install_cmds=[],  # tests run with the factory's interpreter
        test_cmd=["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml={junit}"],
        ok_exit_codes=[0, 1],
        empty_exit_codes=[5],
        test_globs=["test_*.py", "*_test.py"],
        test_dirs=["tests", "test", "testing"],
        protected_files=["conftest.py", "pytest.ini", "tox.ini", "setup.cfg"],
        skip_pattern=r"pytest\.mark\.skip|pytest\.mark\.xfail|pytest\.skip\(|@unittest\.skip",
        right_reason=[
            r"DID NOT RAISE",
            r"^\s*(?:[\w.]*\.)?(?:AttributeError|ImportError|ModuleNotFoundError|NameError|NotImplementedError"
            r"|AssertionError)\b",
            r"(?s)^\s*(?:[\w.]*\.)?TypeError\b.*(?:unexpected keyword argument|positional argument"
            r"|required positional|takes |missing )",
        ],
        test_decl=r"^\s*(async\s+)?def test_\w+\(",
        source_exts=[".py"],
        excludes=["__pycache__/", "*.pyc", ".pytest_cache/"],
        test_writer_hints=(
            "Import the code under test the way the existing tests and repository context show. Symbols that "
            "already exist may be imported at the top of the file. Any NEW symbol the feature introduces (new "
            "functions, classes or modules) must be imported INSIDE each test function, never at module top "
            "level, so that the test file always collects before the feature exists and each test fails "
            "individually instead of crashing collection."
        ),
    ),
    "node-jest": StackProfile(
        name="node-jest",
        detect=["package.json"],
        install_cmds=[["npm", "ci"], ["npm", "install", "--no-save", "jest-junit"]],
        test_cmd=["npx", "jest", "--ci", "--passWithNoTests", "--reporters=default", "--reporters=jest-junit"],
        test_env={
            "JEST_JUNIT_OUTPUT_FILE": "{junit}",
            "JEST_JUNIT_REPORT_TEST_SUITE_ERRORS": "true",
            # file-bound ids: two files may repeat a describe + title (jest-junit placeholders, left as is)
            "JEST_JUNIT_CLASSNAME": "{filepath} {classname}",
        },
        test_globs=_NODE_TEST_GLOBS,
        test_dirs=_NODE_TEST_DIRS,
        protected_files=_NODE_PROTECTED,
        skip_pattern=_NODE_SKIP,
        right_reason=_NODE_RIGHT_REASON,
        compile_error=[_NODE_TS_ERRORS, r"Test suite failed to run"],
        test_decl=_NODE_TEST_DECL,
        source_exts=[".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"],
        symbol_patterns=_NODE_SYMBOLS,
        excludes=_NODE_EXCLUDES,
        test_writer_hints=_NODE_HINTS,
    ),
    "node-vitest": StackProfile(
        name="node-vitest",
        detect=["package.json"],
        install_cmds=[["npm", "ci"]],
        test_cmd=["npx", "vitest", "run", "--passWithNoTests", "--reporter=junit", "--outputFile={junit}"],
        test_globs=_NODE_TEST_GLOBS,
        test_dirs=_NODE_TEST_DIRS,
        protected_files=_NODE_PROTECTED,
        skip_pattern=_NODE_SKIP,
        right_reason=_NODE_RIGHT_REASON,
        compile_error=[],  # Vitest strips types: a missing export fails at run time
        test_decl=_NODE_TEST_DECL,
        source_exts=[".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"],
        symbol_patterns=_NODE_SYMBOLS,
        excludes=_NODE_EXCLUDES,
        test_writer_hints=_NODE_HINTS,
    ),
    # Node's built-in runner (`node --test`), in the root and/or first-level folders: factory/node_test.py runs each
    # test file with Node's own JUnit reporter and names every test after its file. Install commands are set at
    # detection (node_test_install), one per project folder.
    "node-test": StackProfile(
        name="node-test",
        detect=["package.json", "*/package.json"],
        install_cmds=[["npm", "ci"]],
        test_cmd=["{python}", "-m", "factory.node_test", "{junit}"],
        test_globs=_NODE_TEST_GLOBS,
        test_dirs=_NODE_TEST_DIRS,
        protected_files=_NODE_PROTECTED,
        skip_pattern=_NODE_SKIP + r"|\b(?:skip|todo|only)\s*:\s*(?:true|['\"])",
        right_reason=[
            *_NODE_RIGHT_REASON,
            r"ERR_ASSERTION",
            r"ERR_MODULE_NOT_FOUND",
            r"does not provide an export named",
        ],
        # a test file that cannot load whatever the code does (the same list as a guessed setup's, stack_setup.py)
        wrong_reason=[
            r"require is not defined",
            r"Cannot use import statement outside a module",
            r"is not defined in ES module scope",
            r"SyntaxError(?!.*does not provide an export named)",
        ],
        compile_error=[],  # plain JavaScript: a missing export fails at run time
        test_decl=_NODE_TEST_DECL,
        source_exts=[".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"],
        symbol_patterns=_NODE_SYMBOLS,
        excludes=_NODE_EXCLUDES,
        test_writer_hints=_NODE_HINTS + (
            " The tests use Node's built-in runner: `import { test, describe } from 'node:test'` and "
            "`import assert from 'node:assert/strict'` (or require them, if the existing tests do), with no other "
            "test library. Put a new test file where that folder's test script finds it, next to the existing tests."
        ),
    ),
    # a pnpm workspace (an API app and a web app) tested with Vitest: factory/vitest_workspace.py runs each package and
    # merges the reports. Type check, build and lint come from the root scripts (pnpm_scripts), set at detection.
    "pnpm-vitest": StackProfile(
        name="pnpm-vitest",
        detect=["pnpm-workspace.yaml", "pnpm-lock.yaml"],
        install_cmds=[["pnpm", "install", "--frozen-lockfile"]],
        test_cmd=["{python}", "-m", "factory.vitest_workspace", "{junit}"],
        test_globs=_NODE_TEST_GLOBS,
        test_dirs=_NODE_TEST_DIRS,
        protected_files=[*_NODE_PROTECTED, "pnpm-workspace.yaml"],
        skip_pattern=_NODE_SKIP,
        right_reason=_NODE_RIGHT_REASON,
        compile_error=[],  # Vitest strips types: a missing export fails at run time
        test_decl=_NODE_TEST_DECL,
        source_exts=[".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"],
        symbol_patterns=_NODE_SYMBOLS,
        excludes=[*_NODE_EXCLUDES, ".turbo/", "playwright-report/", "test-results/"],
        test_writer_hints=_NODE_HINTS + (
            " The repo is a pnpm workspace tested with Vitest and Testing Library: put a test in the package whose "
            "code it checks, next to that package's existing tests. API tests run against the real PostgreSQL "
            "database the factory starts (Docker Compose); use the repo's own test helpers for it and never mock "
            "the database where the existing API tests do not."
        ),
    ),
    "java-maven": StackProfile(
        name="java-maven",
        detect=["pom.xml"],
        install_cmds=[["mvn", "-q", "-DskipTests", "install"]],
        test_cmd=["mvn", "-q", "test"],
        junit_glob="target/surefire-reports/TEST-*.xml",
        test_globs=_JAVA_TEST_GLOBS,
        test_dirs=["test"],
        skip_pattern=_JAVA_SKIP,
        right_reason=_JAVA_RIGHT_REASON,
        compile_error=_JAVA_COMPILE,
        test_decl=_JAVA_DECL,
        source_exts=_JAVA_SOURCE_EXTS,
        symbol_patterns=_JAVA_SYMBOLS,
        excludes=["target/"],
        test_writer_hints=_JAVA_HINTS,
    ),
    "java-gradle": StackProfile(
        name="java-gradle",
        detect=["build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"],
        install_cmds=[["./gradlew", "build", "-x", "test"]],
        test_cmd=["./gradlew", "cleanTest", "test"],  # gradlew.bat on Windows (see _platform_cmd)
        junit_glob="build/test-results/test/*.xml",
        test_globs=_JAVA_TEST_GLOBS,
        test_dirs=["test"],
        skip_pattern=_JAVA_SKIP,
        right_reason=_JAVA_RIGHT_REASON,
        compile_error=_JAVA_COMPILE,
        test_decl=_JAVA_DECL,
        source_exts=_JAVA_SOURCE_EXTS,
        symbol_patterns=_JAVA_SYMBOLS,
        excludes=["build/", ".gradle/"],
        test_writer_hints=_JAVA_HINTS,
    ),
    "go": StackProfile(
        name="go",
        detect=["go.mod"],
        install_cmds=[["go", "install", "gotest.tools/gotestsum@latest"], ["go", "mod", "download"]],
        test_cmd=["gotestsum", "--junitfile", "{junit}", "--", "./..."],
        test_globs=["*_test.go"],
        test_dirs=["testdata"],
        skip_pattern=r"t\.Skip\(|t\.Skipf\(|t\.SkipNow\(",
        right_reason=[
            r"undefined:",
            r"has no field or method",
            r"not enough arguments",
            r"(?is)\bwant\b.*\bgot\b|\bgot\b.*\bwant\b|\bexpected\b.*\bgot\b",
            r"not implemented",
        ],
        compile_error=[
            r"undefined:",
            r"has no field or method",
            r"not enough arguments in call",
            r"too many arguments in call",
        ],
        test_decl=r"^func Test\w+\(",
        source_exts=[".go"],
        symbol_patterns=[
            r"^(func\s+(?:\([^)]*\)\s*)?\w+[^{]*)",
            r"^(type\s+\w+\s+(?:struct|interface)\b)",
        ],
        test_writer_hints=(
            "Follow the repo's own test layout (tests sit next to the code as *_test.go). Name each new test "
            "file with a factory_ prefix, e.g. factory_pluck_test.go. A missing symbol is a compile error; "
            "reference only the new symbols the feature asks for."
        ),
    ),
    "dotnet": StackProfile(
        name="dotnet",
        detect=["*.csproj", "*.sln"],
        install_cmds=[["dotnet", "restore"]],
        test_cmd=["dotnet", "test", "--logger", "junit;LogFilePath={junit}"],
        test_globs=["*Tests.cs", "*Test.cs"],
        test_dirs=["*.Tests"],
        protected_files=["*Tests.csproj", "*Test.csproj"],
        skip_pattern=r"Skip\s*=|\[Ignore\]|\[Skip\]",
        right_reason=[
            r"CS1061",
            r"CS0103",
            r"NotImplementedException",
            r"MissingMethodException",
            r"Assert\.\w+\(\) Failure|Assert\.",
        ],
        compile_error=[r"CS0103|CS0246|CS1061|CS0117"],
        test_decl=r"\[(?:Fact|Theory|Test|TestMethod|TestCase)\b",
        source_exts=[".cs"],
        symbol_patterns=[
            r"^\s*((?:public|internal)\s+(?:static\s+|abstract\s+|sealed\s+|partial\s+)*"
            r"(?:class|interface|enum|record|struct)\s+\w+[^{]*)",
            r"^\s*(public\s+(?:static\s+|virtual\s+|async\s+)*[\w<>\[\],.? ]+\s+\w+\([^)]*\))",
        ],
        excludes=["bin/", "obj/"],
        test_writer_hints=(
            "Follow the repo's own test project layout. Name each new test class with a Factory prefix, "
            "e.g. FactoryPluckTests.cs. The JUnit logger package (JUnitXml.TestLogger) must be referenced by "
            "the test project. A missing symbol is a compile error; reference only the new symbols asked for."
        ),
    ),
    "rust-cargo": StackProfile(
        name="rust-cargo",
        detect=["Cargo.toml"],
        install_cmds=[["cargo", "fetch"]],
        test_cmd=["cargo", "nextest", "run", "--profile", "ci"],  # needs [profile.ci.junit] in .config/nextest.toml
        junit_glob="target/nextest/ci/junit.xml",
        ok_exit_codes=[0, 100],  # nextest exits 100 when tests fail
        empty_exit_codes=[4],
        test_globs=["*_test.rs"],
        test_dirs=["tests"],
        skip_pattern=r"#\[ignore",
        right_reason=[r"E0425", r"E0599", r"not yet implemented", r"not implemented", r"assertion"],
        compile_error=[r"error\[E0425\]|error\[E0433\]|error\[E0432\]|error\[E0599\]"],
        test_decl=r"#\[(?:tokio::)?test\b",
        source_exts=[".rs"],
        symbol_patterns=[
            r"^\s*(pub(?:\([^)]*\))?\s+(?:async\s+)?(?:fn|struct|enum|trait|type)\s+\w+[^{;]*)",
            r"^\s*((?:async\s+)?fn\s+\w+[^{;]*)",
        ],
        excludes=["target/"],
        test_writer_hints=(
            "Follow the repo's own test layout (integration tests under tests/). Name each new test file with "
            "a factory_ prefix, e.g. tests/factory_pluck.rs. A missing symbol is a compile error; reference "
            "only the new symbols the feature asks for."
        ),
    ),
    "ruby-rspec": StackProfile(
        name="ruby-rspec",
        detect=["Gemfile"],
        install_cmds=[["bundle", "install"]],
        test_cmd=["bundle", "exec", "rspec", "--format", "RspecJunitFormatter", "--out", "{junit}"],
        test_globs=["*_spec.rb"],
        test_dirs=["spec"],
        protected_files=[".rspec", "spec_helper.rb", "rails_helper.rb"],
        skip_pattern=r"\b(?:skip|xit|xdescribe|pending)\b|:skip",
        right_reason=[r"NoMethodError", r"uninitialized constant", r"NotImplementedError", r"expected:", r"RSpec::Expectations"],
        test_decl=r"^\s*(?:it|specify)[\s(]",
        source_exts=[".rb"],
        symbol_patterns=[r"^\s*((?:class|module)\s+[\w:]+[^\n]*)", r"^\s*(def\s+(?:self\.)?\w+[^\n]*)"],
        excludes=[".bundle/", "coverage/"],
        test_writer_hints=(
            "Follow the repo's own spec layout (spec/**/*_spec.rb). Name each new spec file with a factory_ "
            "prefix, e.g. spec/factory_pluck_spec.rb. The gem rspec_junit_formatter must be in the Gemfile."
        ),
    ),
}

DETECT_ORDER: list[str] = [
    "pnpm-vitest", "node-vitest", "node-jest", "node-test", "java-maven", "java-gradle", "go", "dotnet", "rust-cargo", "ruby-rspec",
    "python-pytest",
]


def get_profile(name: str) -> StackProfile:
    try:
        return BUILTIN[name]
    except KeyError:
        raise FactoryError(f"unknown stack {name!r}; known stacks: {', '.join(BUILTIN)}") from None


def _node_runners(repo: Path) -> set[str]:
    """Which Node test runners package.json names, as profile names."""
    try:
        data = json.loads((repo / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    deps: set[str] = set()
    for key in ("dependencies", "devDependencies"):
        table = data.get(key)
        if isinstance(table, dict):
            deps.update(table)
    scripts = data.get("scripts")
    test_script = scripts.get("test", "") if isinstance(scripts, dict) else ""
    test_script = test_script if isinstance(test_script, str) else ""
    found = set()
    if "vitest" in deps or re.search(r"\bvitest\b", test_script):
        found.add("node-vitest")
    if "jest" in deps or re.search(r"\bjest\b", test_script):
        found.add("node-jest")
    return found


def nested_node_profile(repo: Path) -> StackProfile | None:
    """The Node profile for a repo whose Node projects sit in first-level folders (`frontend/`, `server/`) and
    that has no package.json at its root; None otherwise.

    Its install commands are dropped: `npm ci` at a root without package.json fails, so the operator's test
    command installs and runs each project. What is kept is what judges the tests: the test file patterns, the
    right-reason checks, the protected runner config and the test-writer hints. The generic profile would accept
    any failure that mentions "error" or "undefined" as the right reason, a broken test setup included.
    """
    repo = Path(repo)
    if (repo / "package.json").exists():
        return None
    runners: set[str] = set()
    for folder in sorted(p for p in repo.iterdir() if p.is_dir()):
        if folder.name.startswith(".") or folder.name == "node_modules":
            continue
        if (folder / "package.json").is_file():
            runners |= _node_runners(folder)
    for name in DETECT_ORDER:
        if name in runners:
            return BUILTIN[name].model_copy(update={"install_cmds": []})
    return None


def detect_profiles(repo: Path) -> list[StackProfile]:
    """All profiles whose marker files sit at the repo root (node-test: also a first-level folder), in DETECT_ORDER
    order."""
    repo = Path(repo)
    node = None
    found: list[StackProfile] = []
    for name in DETECT_ORDER:
        profile = BUILTIN[name]
        if not any(any(repo.glob(pattern)) for pattern in profile.detect):
            continue
        if name == "node-test":
            if not node_test.projects(repo):
                continue
            profile = node_test_install(profile, repo)
        elif name.startswith("node-"):
            node =_node_runners(repo) if node is None else node
            if name not in node:
                continue
        if name == "pnpm-vitest":
            profile = with_pnpm_scripts(profile, repo)
            return [profile]  # a pnpm repo is never installed with npm: no other Node profile is tried
        found.append(profile)
    return found


def node_test_install(profile: StackProfile, repo: Path) -> StackProfile:
    """One install per project folder: the root's (which also installs npm workspaces), then each first-level
    folder's with `--prefix`. `npm ci` where there is a lockfile, else `npm install`."""
    repo = Path(repo)
    root = repo / "package.json"
    cmds: list[list[str]] = [["npm", "ci"]] if root.is_file() else []  # install_commands drops ci without a lock
    workspaces = set(node_test._workspace_folders(repo))
    for folder in node_test.project_folders(repo):
        if folder == "." or folder in workspaces:
            continue
        locked = (repo / folder / "package-lock.json").is_file()
        cmds.append(["npm", "ci" if locked else "install", "--prefix", folder])
    return profile.model_copy(update={"install_cmds": cmds})


TYPECHECK_SCRIPTS = ("typecheck", "type-check", "check-types", "tsc")


def pnpm_scripts(repo: Path) -> dict[str, str]:
    try:
        data = json.loads((Path(repo) / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return {k: v for k, v in scripts.items() if isinstance(v, str) and v.strip()} if isinstance(scripts, dict) else {}


def with_pnpm_scripts(profile: StackProfile, repo: Path) -> StackProfile:
    """Type check then build (as the repo's CI does) and lint, from the root package.json scripts that exist."""
    scripts = pnpm_scripts(repo)
    builds = [["pnpm", "run", name] for name in TYPECHECK_SCRIPTS if name in scripts][:1]
    if "build" in scripts:
        builds.append(["pnpm", "run", "build"])
    return profile.model_copy(update={"build_cmds": builds,
                                      "lint_cmd": ["pnpm", "run", "lint"] if "lint" in scripts else []})


def _platform_cmd(tokens: list[str]) -> list[str]:
    """Windows has no ./gradlew; its wrapper is gradlew.bat."""
    if sys.platform == "win32" and tokens and tokens[0] == "./gradlew":
        return ["gradlew.bat", *tokens[1:]]
    return list(tokens)


def install_commands(profile: StackProfile, repo: Path) -> list[list[str]]:
    """The profile's install commands; `npm ci` falls back to `npm install` without a lockfile."""
    lockfile = (Path(repo) / "package-lock.json").exists()
    commands = []
    for cmd in profile.install_cmds:
        if cmd == ["npm", "ci"] and not lockfile:
            cmd = ["npm", "install"]
        if cmd[:2] == ["pnpm", "install"] and not (Path(repo) / "pnpm-lock.yaml").exists():
            cmd = ["pnpm", "install"]
        commands.append(_platform_cmd(cmd))
    return commands


_PY_EXCLUDE = r"(\.venv|venv|node_modules|\.git|site-packages)"


def _node_build(repo: Path) -> list[str] | None:
    try:
        data = json.loads((repo / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if isinstance(scripts, dict) and isinstance(scripts.get("build"), str) and scripts["build"].strip():
        return ["npm", "run", "build"]
    if (repo / "tsconfig.json").is_file():
        return ["npx", "tsc", "--noEmit"]
    return None


def build_command(profile: StackProfile, repo: Path, python: str | None = None) -> list[str] | None:
    """The command that builds the finished code for the end-of-run build check, or None when the stack has none.

    Node: `npm run build` when package.json has a build script, else `npx tsc --noEmit` when there is a tsconfig.
    Python: `compileall` (a syntax check; the tests already import the code). Gradle and Maven build without tests.
    `python` defaults to the interpreter the profile's test command was pinned to, else this one.
    """
    repo = Path(repo)
    name = profile.name
    if name.startswith("node-"):
        cmd = _node_build(repo)
    elif name == "python-pytest":
        if python is None:
            first = profile.test_cmd[0] if profile.test_cmd else "{python}"
            python = first if "python" in Path(first).name.lower() and "{" not in first else sys.executable
        cmd = [python, "-m", "compileall", "-q", "-x", _PY_EXCLUDE, "."]
    elif name == "java-gradle":
        wrapper = (repo / "gradlew").is_file() or (repo / "gradlew.bat").is_file()
        cmd = ["./gradlew" if wrapper else "gradle", "build", "-x", "test"]
    elif name == "java-maven":
        cmd = ["mvn", "-q", "-DskipTests", "package"]
    else:
        return None
    return _platform_cmd(cmd) if cmd else None


# ---- build commands found in the repo itself, whatever the stack ----

MAX_BUILD_FOLDERS = 4  # first-level folders built when the root has no build of its own
_NOT_PROJECT_FOLDERS = {"node_modules", "vendor", "dist", "build", "target", "out", "bin", "obj", "docs", "venv"}
_MAKE_BUILD_TARGET = re.compile(r"^build\s*:", re.MULTILINE)


def _package_build_script(folder: Path) -> bool:
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return isinstance(scripts, dict) and isinstance(scripts.get("build"), str) and bool(scripts["build"].strip())


def _folder_build(repo: Path, rel: str, python: str) -> list[str] | None:
    """The build command the project in `rel` ("." for the root) declares, run from the repo root; None if
    the folder has none. The project's own build script comes first, then its build tool's standard build.
    Each command names its folder with the tool's own flag, so every command runs from the repo root."""
    folder = repo if rel == "." else repo / rel
    root = rel == "."

    def files(*patterns: str) -> bool:
        return any(next(folder.glob(p), None) is not None for p in patterns)

    if (folder / "package.json").is_file() and _package_build_script(folder):
        return ["npm", "run", "build"] + ([] if root else ["--prefix", rel])
    if (folder / "tsconfig.json").is_file():
        return ["npx", "tsc", "--noEmit"] + ([] if root else ["-p", rel])
    if (folder / "pom.xml").is_file():
        return ["mvn", "-q", "-DskipTests", "package"] + ([] if root else ["-f", f"{rel}/pom.xml"])
    if files("build.gradle", "build.gradle.kts"):
        if (folder / "gradlew").is_file() or (folder / "gradlew.bat").is_file():
            wrapper = "./gradlew" if root else f"{rel}/gradlew"
            if sys.platform == "win32":
                wrapper = "gradlew.bat" if root else f"{rel}\\gradlew.bat"
            return [wrapper, "build", "-x", "test"] + ([] if root else ["-p", rel])
        return ["gradle", "build", "-x", "test"] + ([] if root else ["-p", rel])
    if (folder / "go.mod").is_file():
        return ["go", "build", "./..."] if root else ["go", "-C", rel, "build", "./..."]
    if (folder / "Cargo.toml").is_file():
        return ["cargo", "build"] + ([] if root else ["--manifest-path", f"{rel}/Cargo.toml"])
    if files("*.sln", "*.csproj", "*.fsproj"):
        return ["dotnet", "build"] + ([] if root else [rel])
    try:
        makefile = (folder / "Makefile").read_text(encoding="utf-8") if (folder / "Makefile").is_file() else ""
    except (OSError, UnicodeDecodeError):
        makefile = ""
    if _MAKE_BUILD_TARGET.search(makefile):
        return ["make", "build"] if root else ["make", "-C", rel, "build"]
    if files("pyproject.toml", "setup.py", "setup.cfg"):
        return [python, "-m", "compileall", "-q", "-x", _PY_EXCLUDE, rel]
    return None


def find_build_cmds(repo: Path, python: str | None = None) -> list[list[str]]:
    """The build commands the repo itself declares, for any stack: the root project's build, else one per
    first-level project folder (`frontend/`, `server/`, at most MAX_BUILD_FOLDERS). Empty when there is none.

    Looked for, per folder: a package.json "build" script, a tsconfig, Maven, Gradle (its wrapper first), Go,
    Cargo, .NET, a Makefile "build" target, a Python project (a syntax check with compileall).
    """
    repo = Path(repo)
    python = python or sys.executable
    root = _folder_build(repo, ".", python)
    if root:
        return [_platform_cmd(root)]
    cmds: list[list[str]] = []
    try:
        folders = sorted(p for p in repo.iterdir() if p.is_dir())
    except OSError:
        return []
    for folder in folders:
        if folder.name.startswith(".") or folder.name in _NOT_PROJECT_FOLDERS:
            continue
        cmd = _folder_build(repo, folder.name, python)
        if cmd:
            cmds.append(_platform_cmd(cmd))
        if len(cmds) == MAX_BUILD_FOLDERS:
            break
    return cmds


def _profile_python(profile: StackProfile) -> str:
    """The interpreter the profile's test command was pinned to, else this one."""
    first = profile.test_cmd[0] if profile.test_cmd else "{python}"
    return first if "python" in Path(first).name.lower() and "{" not in first else sys.executable


def build_commands(profile: StackProfile, repo: Path, python: str | None = None) -> list[list[str]]:
    """The commands that build the code: the profile's own (`build_cmds`, from the model or a run's check),
    else the ones the repo declares (find_build_cmds), else the stack's standard build (build_command)."""
    python = python or _profile_python(profile)
    if profile.build_cmds:
        return [[t.replace("{python}", python) for t in cmd] for cmd in profile.build_cmds if cmd]
    found = find_build_cmds(repo, python)
    if found:
        return found
    cmd = build_command(profile, repo, python)
    return [cmd] if cmd else []


_PLACEHOLDER = re.compile(r"\{(python|junit|junit_dir)\}")


def _substitute(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def render_cmd(tokens: list[str], junit: Path, junit_dir: Path, python: str) -> list[str]:
    """Fill {python}, {junit} and {junit_dir} inside each token; every token stays one argv item."""
    values = {"python": str(python), "junit": str(junit), "junit_dir": str(junit_dir)}
    return _platform_cmd([_substitute(token, values) for token in tokens])


def render_env(env: dict[str, str], junit: Path, junit_dir: Path, python: str) -> dict[str, str]:
    values = {"python": str(python), "junit": str(junit), "junit_dir": str(junit_dir)}
    return {key: _substitute(value, values) for key, value in env.items()}


def with_test_cmd(profile: StackProfile, cmd: list[str]) -> StackProfile:
    """A copy of `profile` that runs `cmd` (a user override); everything else is unchanged."""
    return profile.model_copy(update={"test_cmd": list(cmd)})


def _posix(path: str) -> PurePosixPath:
    text = path.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return PurePosixPath(text)


def _any_match(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _glob_match(path: str, pattern: str) -> bool:
    """fnmatch, but each '**/' may also stand for no folder at all, as in a shell or .gitignore glob.

    Plain fnmatch reads 'test/**/*.test.js' as needing at least one sub-folder, so it
    would reject 'test/a.test.js'.
    """
    if fnmatch.fnmatchcase(path, pattern):
        return True
    start = pattern.find("**/")
    while start >= 0:
        if _glob_match(path, pattern[:start] + pattern[start + 3:]):
            return True
        start = pattern.find("**/", start + 3)
    return False


def _in_test_dir(parts: tuple[str, ...], test_dir: str) -> bool:
    """True if a folder of the path matches `test_dir`.

    A rule without '/' (such as 'tests') matches any one folder name. A rule with '/'
    (such as 'server/test') matches the leading folders of the path.
    """
    rule = test_dir.strip("/")
    if "/" not in rule:
        return any(fnmatch.fnmatchcase(part, rule) for part in parts)
    return any(_glob_match("/".join(parts[:end]), rule) for end in range(1, len(parts) + 1))


def is_test_path(profile: StackProfile, path: str) -> bool:
    posix = _posix(path)
    if any(_in_test_dir(posix.parts[:-1], test_dir) for test_dir in profile.test_dirs):
        return True
    return any(_glob_match(posix.name, g) or _glob_match(posix.as_posix(), g) for g in profile.test_globs)


# Files that declare a project's dependencies. The Coder may change them (to add a library); a rule file may name a
# dependency it applies to ("<!-- factory: only-if-repo-uses NAME -->"), checked against these files.
DEPENDENCY_FILES = [
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
    "requirements*.txt", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock", "pyproject.toml", "setup.py",
    "pom.xml", "build.gradle", "build.gradle.kts", "gradle.properties", "libs.versions.toml",
    "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "Gemfile", "Gemfile.lock", "composer.json", "composer.lock",
    "Directory.Packages.props", "packages.config",
]


def is_dependency_file(name: str) -> bool:
    """True for a basename (or basename glob) that names a dependency file."""
    return any(fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(pattern, name) for pattern in DEPENDENCY_FILES)


def is_protected_path(profile: StackProfile, path: str) -> bool:
    """A test file, or runner config the Coder must not touch."""
    return is_test_path(profile, path) or _any_match(_posix(path).name, profile.protected_files)


def is_artifact(profile: StackProfile, path: str) -> bool:
    """Build output or interpreter byproducts that a test run leaves in the repo."""
    posix = _posix(path)
    if "__pycache__" in posix.parts or posix.suffix in (".pyc", ".pyo"):
        return True
    for pattern in profile.excludes:
        if pattern.endswith("/"):
            if _any_match_any(posix.parts[:-1], pattern[:-1]):
                return True
        elif fnmatch.fnmatchcase(posix.name, pattern) or fnmatch.fnmatchcase(posix.as_posix(), pattern):
            return True
    return False


def _any_match_any(parts: tuple[str, ...], pattern: str) -> bool:
    return any(fnmatch.fnmatchcase(part, pattern) for part in parts)


def count_test_decls(profile: StackProfile, text: str) -> int:
    return len(re.findall(profile.test_decl, text, flags=re.MULTILINE))
