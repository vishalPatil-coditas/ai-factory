"""Codebase analyst: tree + symbol index, plus one cheap summary call, cached by HEAD sha."""

import ast
import subprocess
from pathlib import Path, PurePosixPath

from factory import prompts
from factory.llm import LLMClient
from factory.workspace import head

MAX_INDEX_LINES = 300


def _git_files(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    return sorted(f for f in out.split("\0") if f)


def _is_test_file(rel: str) -> bool:
    p = PurePosixPath(rel)
    return "tests" in p.parts[:-1] or p.name.startswith("test_") or p.name.endswith("_test.py")


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _is_public(name: str) -> bool:
    return not name.startswith("_")


def _file_symbols(tree: ast.Module) -> list[str]:
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and _is_public(node.name):
            bases = f"({', '.join(ast.unparse(b) for b in node.bases)})" if node.bases else ""
            lines.append(f"  class {node.name}{bases}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    _is_public(sub.name) or sub.name == "__init__"
                ):
                    lines.append(f"    {_signature(sub)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_public(node.name):
            lines.append(f"  {_signature(node)}")
    return lines


def _symbol_index(repo: Path, files: list[str]) -> tuple[list[str], list[str]]:
    index: list[str] = []
    skipped: list[str] = []
    for rel in files:
        if not rel.endswith(".py") or _is_test_file(rel):
            continue
        try:
            source = (repo / rel).read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source)
        except (SyntaxError, ValueError, OSError):
            skipped.append(rel)
            continue
        symbols = _file_symbols(tree)
        if symbols:
            index.append(f"{rel}:")
            index.extend(symbols)
    if len(index) > MAX_INDEX_LINES:
        index = [*index[:MAX_INDEX_LINES], "... (index truncated)"]
    return index, skipped


def build_context(repo: Path, llm: LLMClient, cache_dir: Path) -> str:
    cache_file = cache_dir / f"{head(repo)}.md"
    if cache_file.is_file():
        return cache_file.read_text(encoding="utf-8")

    files = _git_files(repo)
    index, skipped = _symbol_index(repo, files)
    parts = ["## Files", *files, "", "## Symbols (public, non-test)", *index]
    if skipped:
        parts += ["", "## Could not parse (skipped)", *skipped]
    deterministic = "\n".join(parts)

    summary = llm.complete(
        "cheap",
        [{"role": "user", "content": prompts.load("analyst", deterministic=deterministic)}],
        agent="analyst",
    )
    result = f"{deterministic}\n\n## Conventions and test command\n{summary.strip()}\n"

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(result, encoding="utf-8", newline="\n")
    return result
