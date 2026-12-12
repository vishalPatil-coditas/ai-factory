"""Run Vitest in every package of a pnpm workspace and merge the JUnit reports into one file.

The test command of the `pnpm-vitest` profile: `python -m factory.vitest_workspace <junit path>`, run from the repo
root. A guessed `pnpm -r test` cannot name one report file per package, and a model asked to write the command got it
wrong in three of eight runs; this script is deterministic.

- Packages: the folders the `packages:` globs of pnpm-workspace.yaml name (`!` globs excluded) that hold a
  package.json, else the root. A package runs when it uses Vitest (a dependency, a `vitest.config.*`, or a test script
  that calls it).
- Each runs `pnpm --dir <package> exec vitest run --passWithNoTests --reporter=default --reporter=junit
  --outputFile.junit=<report>`, one after another (API tests share one database).
- Vitest run once at the root instead, when the root config lists the projects (a `vitest.workspace.*`, or a
  `vitest.config.*` with `projects:`), or when no package uses Vitest but the root does: a package run without the
  root config would miss its environment (jsdom, setup files).
- Each test's classname becomes `<package dir>/<file>`, so ids name the file from the repo root and two packages never
  collide.
- Exit 0 when every package passed, 1 when tests failed, 2 when a package gave no report (a crash).
"""

import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

TIMEOUT_S = 1800


def workspace_globs(repo: Path) -> list[str]:
    try:
        data = yaml.safe_load((repo / "pnpm-workspace.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    packages = data.get("packages") if isinstance(data, dict) else None
    return [str(p) for p in packages or [] if isinstance(p, str)]


def packages(repo: Path) -> list[str]:
    """Repo-relative posix paths of the workspace packages, sorted; ["."] when there is no workspace."""
    globs = workspace_globs(repo)
    if not globs:
        return ["."] if (repo / "package.json").is_file() else []
    found: set[str] = set()
    excluded: set[str] = set()
    for pattern in globs:
        target = excluded if pattern.startswith("!") else found
        for path in repo.glob(pattern.lstrip("!").rstrip("/")):
            if path.is_dir() and (path / "package.json").is_file() and "node_modules" not in path.parts:
                target.add(path.relative_to(repo).as_posix())
    return sorted(found - excluded)


def uses_vitest(folder: Path) -> bool:
    if any(folder.glob("vitest.config.*")) or any(folder.glob("vitest.workspace.*")):
        return True
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    for key in ("dependencies", "devDependencies"):
        if isinstance(data.get(key), dict) and "vitest" in data[key]:
            return True
    scripts = data.get("scripts")
    return isinstance(scripts, dict) and "vitest" in str(scripts.get("test", ""))


ROOT_CONFIGS = ("vitest.config.ts", "vitest.config.mts", "vitest.config.js", "vitest.config.mjs", "vitest.config.cts",
                "vitest.config.cjs")


def root_projects(repo: Path) -> bool:
    """The root config runs every package itself (Vitest 3+ `test.projects`, or a workspace file)."""
    if any(repo.glob("vitest.workspace.*")):
        return True
    for name in ROOT_CONFIGS:
        try:
            if "projects" in (repo / name).read_text(encoding="utf-8"):
                return True
        except OSError:
            continue
    return False


def plan(repo: Path) -> list[str]:
    """The folders to run Vitest in, in order: ["."] for one root run, else each package that uses Vitest."""
    if (repo / "package.json").is_file() and root_projects(repo):
        return ["."]
    todo = [p for p in packages(repo) if uses_vitest(repo / p)]
    if not todo and "." not in packages(repo) and uses_vitest(repo):
        return ["."]
    return todo


def vitest_cmd(package: str, report: Path) -> list[str]:
    return ["pnpm", "--dir", package, "exec", "vitest", "run", "--passWithNoTests", "--reporter=default",
            "--reporter=junit", f"--outputFile.junit={report}"]


def merge(reports: list[tuple[str, Path]], out: Path) -> None:
    """One <testsuites> with every package's suites; classnames (and file attributes) prefixed with the package."""
    root = ET.Element("testsuites")
    for package, report in reports:
        tree = ET.parse(report).getroot()
        suites = [tree] if tree.tag == "testsuite" else list(tree.iter("testsuite"))
        for suite in suites:
            for case in suite.iter("testcase"):
                for attr in ("classname", "file"):
                    value = case.get(attr)
                    if value and package != "." and not Path(value).is_absolute():
                        case.set(attr, f"{package}/{value}")
            root.append(suite)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)


def main(argv: list[str], run=subprocess.run) -> int:
    if len(argv) != 1:
        print("usage: python -m factory.vitest_workspace <junit path>", file=sys.stderr)
        return 2
    out, repo = Path(argv[0]), Path.cwd()
    todo = plan(repo)
    if not todo:
        print("[vitest_workspace] no workspace package uses Vitest", file=sys.stderr)
        merge([], out)
        return 0
    code, reports = 0, []
    with tempfile.TemporaryDirectory() as tmp:
        for index, package in enumerate(todo):
            report = Path(tmp) / f"{index}.xml"
            print(f"[vitest_workspace] {package}", flush=True)
            try:
                done = run(vitest_cmd(package, report), cwd=repo, env=os.environ.copy(), timeout=TIMEOUT_S)
                returncode = done.returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"[vitest_workspace] {package}: {exc}", file=sys.stderr)
                returncode = 2
            if report.is_file() and report.stat().st_size > 0:
                reports.append((package, report))
                code = max(code, 1 if returncode else 0)
            else:
                print(f"[vitest_workspace] {package}: no test report (exit {returncode})", file=sys.stderr)
                code = 2
        try:
            merge(reports, out)
        except (ET.ParseError, OSError) as exc:
            print(f"[vitest_workspace] cannot merge the reports: {exc}", file=sys.stderr)
            return 2
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
