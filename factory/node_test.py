"""Run the tests of a repo that uses Node's built-in test runner (`node --test`) and write one JUnit report.

The test command of the `node-test` profile: `python -m factory.node_test <junit path>`, run from the repo root. Run
20261212-130908 had no profile for `node --test`. The model guessed twice and failed both times: once with reporter
flags in NODE_OPTIONS, which Node refuses, and once with no JUnit report at all (every test passed, but the run
counted as a crash). This script is deterministic.

- Projects: the root and each first-level folder (plus npm `workspaces`) whose package.json `test` script calls
  `node --test`. The test files are the patterns that script names (`node --test test/*.test.js`), else Node's own
  default patterns. Both are expanded here: Node does not search a folder given by name, and the shell that would
  expand `test/*.test.js` is not involved. A test file added later (by the factory) is picked up the same way.
- Each test file runs on its own (`node --test <file>`) from its project folder, as `npm test` would run it, with
  the script's other Node flags (`--import tsx`, `--env-file=.env`). That way each test can be tied to its file: Node's
  JUnit reporter does not record the file, so a combined run reports every test as `test::<title>`. Files run in
  parallel, as Node itself runs them, or one at a time when the script sets `--test-concurrency=1`.
- Each test's classname becomes its file's path from the repo root (`server/test/a.test.js`, followed by the names
  of the enclosing `describe` blocks), so ids name the file and two files never collide. A file that fails to load is
  one failed test named after the file; its name becomes the repo-relative path too.
- Exit 0 when every test passed, 1 when tests failed, 2 when a file gave no report (a crash).
"""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

TIMEOUT_S = 1800
MAX_WORKERS = 8
# Node's own default patterns (node --test with no file argument), Node 22
DEFAULT_PATTERNS = [
    f"{prefix}.{ext}"
    for prefix in ("**/*.test", "**/*-test", "**/*_test", "**/test-*", "**/test", "**/test/**/*")
    for ext in ("cjs", "mjs", "js")
]
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\|")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
# Node flags whose value is the next token (when not written as --flag=value)
_FLAGS_WITH_VALUE = {
    "--import", "--require", "-r", "--loader", "--experimental-loader", "--env-file", "--conditions", "-C",
    "--input-type", "--test-name-pattern", "--test-skip-pattern", "--test-concurrency", "--test-timeout",
    "--test-reporter", "--test-reporter-destination", "--test-shard", "--test-coverage-include",
    "--test-coverage-exclude", "--test-isolation", "--title",
}
# flags this script sets itself, or that would stop a run from ending
_DROPPED_FLAGS = {"--test", "--test-reporter", "--test-reporter-destination", "--watch", "--watch-path"}
_NOT_PROJECT_FOLDERS = {"node_modules", "vendor", "dist", "build", "coverage"}
_NODE_TEST = re.compile(r"\bnode\b[^&|;]*\s--test(?![\w-])")


@dataclass
class Project:
    folder: str  # repo-relative posix path, "." for the root
    flags: list[str] = field(default_factory=list)  # the script's other Node flags, passed on to every file
    patterns: list[str] = field(default_factory=list)  # relative to the folder; empty means Node's defaults

    @property
    def sequential(self) -> bool:
        for i, flag in enumerate(self.flags):
            value = flag.split("=", 1)[1] if "=" in flag else (self.flags[i + 1] if i + 1 < len(self.flags) else "")
            if flag.split("=", 1)[0] == "--test-concurrency" and value.strip() == "1":
                return True
        return False


def _package(folder: Path) -> dict:
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def test_script(folder: Path) -> str:
    scripts = _package(folder).get("scripts")
    script = scripts.get("test") if isinstance(scripts, dict) else None
    return script if isinstance(script, str) else ""


def uses_node_test(script: str) -> bool:
    return bool(_NODE_TEST.search(script))


def _node_invocations(script: str) -> list[list[str]]:
    """The argument lists (after `node`) of each `node ... --test ...` command in a package.json script."""
    found = []
    for segment in _SEGMENT_SPLIT.split(script):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            continue
        while tokens and (_ASSIGNMENT.match(tokens[0]) or tokens[0] in ("cross-env", "env")):
            tokens = tokens[1:]
        if tokens and PurePosixPath(tokens[0]).name in ("node", "node.exe") and "--test" in tokens[1:]:
            found.append(tokens[1:])
    return found


def parse_script(folder: str, script: str) -> Project | None:
    """The project a test script describes, or None when it never calls `node --test`."""
    invocations = _node_invocations(script)
    if not invocations:
        return None
    project = Project(folder)
    for args in invocations:
        i = 0
        while i < len(args):
            token = args[i]
            name = token.split("=", 1)[0]
            takes_value = token.startswith("-") and "=" not in token and name in _FLAGS_WITH_VALUE
            value = [args[i + 1]] if takes_value and i + 1 < len(args) else []
            if token.startswith("-"):
                if name not in _DROPPED_FLAGS and token not in project.flags:
                    project.flags += [token, *value]
            else:
                project.patterns.append(token.removeprefix("./"))
            i += 1 + len(value)
    return project


def _workspace_folders(repo: Path) -> list[str]:
    workspaces = _package(repo).get("workspaces")
    if isinstance(workspaces, dict):  # yarn's {"packages": [...]}
        workspaces = workspaces.get("packages")
    folders = []
    for pattern in workspaces if isinstance(workspaces, list) else []:
        if not isinstance(pattern, str) or pattern.startswith("!"):
            continue
        for path in sorted(repo.glob(pattern.rstrip("/"))):
            if path.is_dir() and (path / "package.json").is_file() and "node_modules" not in path.parts:
                folders.append(path.relative_to(repo).as_posix())
    return folders


def project_folders(repo: Path) -> list[str]:
    """The root (when it has a package.json), each first-level folder with one, and the npm workspaces."""
    folders = ["."] if (repo / "package.json").is_file() else []
    try:
        children = sorted(p for p in repo.iterdir() if p.is_dir())
    except OSError:
        children = []
    for child in children:
        if child.name.startswith(".") or child.name in _NOT_PROJECT_FOLDERS:
            continue
        if (child / "package.json").is_file():
            folders.append(child.name)
    return list(dict.fromkeys([*folders, *_workspace_folders(repo)]))


def projects(repo: Path) -> list[Project]:
    """The projects whose test script runs `node --test`, root first."""
    found = []
    for folder in project_folders(repo):
        project = parse_script(folder, test_script(repo if folder == "." else repo / folder))
        if project is not None:
            found.append(project)
    return found


def _expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    head, tail = pattern[:match.start()], pattern[match.end():]
    return [out for option in match.group(1).split(",") for out in _expand_braces(head + option + tail)]


def _hidden_or_vendored(rel: PurePosixPath, pattern: str) -> bool:
    """A file in node_modules or a dot-folder is a test file only when the pattern names that folder itself."""
    literal = set(PurePosixPath(pattern).parts)
    return any((part == "node_modules" or part.startswith(".")) and part not in literal for part in rel.parts[:-1])


def test_files(repo: Path, project: Project, skip: list[str] = ()) -> list[str]:
    """The project's test files, repo-relative and sorted; files under the `skip` folders are left out."""
    base = repo if project.folder == "." else repo / project.folder
    patterns = project.patterns or DEFAULT_PATTERNS
    found: set[str] = set()
    for pattern in patterns:
        for expanded in _expand_braces(pattern):
            if Path(expanded).is_absolute() or ".." in PurePosixPath(expanded).parts:
                continue
            try:
                matches = list(base.glob(expanded)) if any(c in expanded for c in "*?[") else [base / expanded]
            except (OSError, ValueError):
                continue
            for path in matches:
                if not path.is_file():
                    continue
                rel = path.relative_to(base)
                if _hidden_or_vendored(PurePosixPath(rel.as_posix()), expanded):
                    continue
                found.add(path.relative_to(repo).as_posix())
    return sorted(f for f in found if not any(f.startswith(folder + "/") for folder in skip))


def plan(repo: Path) -> list[tuple[Project, list[str]]]:
    """Each project with its test files. The root's default patterns skip the folders that are projects themselves,
    so no file runs twice."""
    todo = projects(repo)
    own = [p.folder for p in todo if p.folder != "."]
    return [(p, test_files(repo, p, own if p.folder == "." else [])) for p in todo]


def node_cmd(project: Project, file_in_project: str, report: Path) -> list[str]:
    return ["node", *project.flags, "--test", "--test-reporter=spec", "--test-reporter=junit",
            "--test-reporter-destination=stdout", f"--test-reporter-destination={report}", file_in_project]


def _relabel(report: Path, rel: str, file_in_project: str) -> list[ET.Element]:
    """The report's top-level elements, each testcase's classname set to `rel` (then its describe blocks)."""
    root = ET.parse(report).getroot()

    def walk(element: ET.Element, suites: list[str]) -> None:
        for child in element:
            if child.tag == "testsuite":
                walk(child, [*suites, child.get("name", "")])
            elif child.tag == "testcase":
                child.set("classname", " ".join([rel, *[s for s in suites if s]]))
                if child.get("name") in (file_in_project, f"./{file_in_project}"):  # the file failed to load
                    child.set("name", rel)

    walk(root, [])
    return list(root) if root.tag == "testsuites" else [root]


@dataclass
class _Outcome:
    rel: str
    output: str
    returncode: int
    elements: list[ET.Element] | None  # None: no usable report


def _run_one(repo: Path, project: Project, rel: str, tmp: Path, index: int, run) -> _Outcome:
    cwd = repo if project.folder == "." else repo / project.folder
    in_project = rel if project.folder == "." else rel[len(project.folder) + 1:]
    report = tmp / f"{index}.xml"
    try:
        done = run(node_cmd(project, in_project, report), cwd=cwd, env=os.environ.copy(), timeout=TIMEOUT_S,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        output, returncode = done.stdout or "", done.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _Outcome(rel, f"[node_test] {rel}: {exc}\n", 2, None)
    if not report.is_file() or report.stat().st_size == 0:
        return _Outcome(rel, output, returncode, None)
    try:
        return _Outcome(rel, output, returncode, _relabel(report, rel, in_project))
    except ET.ParseError as exc:
        return _Outcome(rel, f"{output}\n[node_test] {rel}: unreadable report: {exc}\n", returncode, None)


def _workers(project: Project) -> int:
    return 1 if project.sequential else max(1, min(MAX_WORKERS, (os.cpu_count() or 2) - 1))


def main(argv: list[str], run=subprocess.run) -> int:
    if len(argv) != 1:
        print("usage: python -m factory.node_test <junit path>", file=sys.stderr)
        return 2
    out, repo = Path(argv[0]), Path.cwd()
    out.parent.mkdir(parents=True, exist_ok=True)
    merged = ET.Element("testsuites")
    code = 0
    with tempfile.TemporaryDirectory() as tmp:
        index = 0
        for project, files in plan(repo):
            print(f"[node_test] {project.folder}: {len(files)} test file(s)", flush=True)
            jobs = []
            for rel in files:
                jobs.append((rel, index))
                index += 1
            with ThreadPoolExecutor(max_workers=_workers(project)) as pool:
                outcomes = list(pool.map(lambda job: _run_one(repo, project, job[0], Path(tmp), job[1], run), jobs))
            for outcome in outcomes:
                print(outcome.output, end="" if outcome.output.endswith("\n") else "\n", flush=True)
                if outcome.elements is None:
                    print(f"[node_test] {outcome.rel}: no test report (exit {outcome.returncode})", file=sys.stderr)
                    code = 2
                    continue
                merged.extend(outcome.elements)
                if outcome.returncode:
                    code = max(code, 1)
    ET.ElementTree(merged).write(out, encoding="utf-8", xml_declaration=True)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
