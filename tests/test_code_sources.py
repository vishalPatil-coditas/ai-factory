import subprocess

from factory import code_sources
from factory.code_sources import HEADING, find_sources, problem_identifiers, source_excerpts
from factory.stacks import BUILTIN

PROFILE = BUILTIN["node-vitest"]

STORE = """import { create } from 'zustand';
import { persist } from 'zustand/middleware';

export const useUiStore = create(
  persist(
    (set) => ({
      theme: 'light',
      viewMode: 'list',
      setViewMode: (mode) => set({ viewMode: mode }),
    }),
    { name: 'ui' },
  ),
);
"""
HEADER = """import { useUiStore } from '../stores/ui.store';

export function Header() {
  const { viewMode, setViewMode } = useUiStore();
  return ['list', 'card'].map((mode) => (
    <button aria-label={mode} onClick={() => setViewMode(mode)} data-on={viewMode === mode} />
  ));
}
"""
PROBLEM = ("Change the default view mode for the feed page from **List** to **Card** view. "
           "Keep the existing view-mode controls so users can switch afterward.")


def _repo(tmp_path, files):
    repo = tmp_path / "web"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    return repo


def test_problem_identifiers_joins_word_pairs_and_keeps_backticked_names():
    ids = problem_identifiers("Rename `ui.store.setViewMode` and change the default view mode for the user.")
    assert ids[0] == "setViewMode"
    assert "viewMode" in ids and "view_mode" in ids
    assert "theDefault" not in ids and "defaultView" not in ids  # stop words never form one
    assert "theUser" not in ids


def test_find_sources_puts_the_file_that_defines_the_name_first(tmp_path):
    repo = _repo(tmp_path, {
        "src/components/Header.tsx": HEADER,
        "src/stores/ui.store.ts": STORE,
        "src/stores/ui.store.test.ts": "it('x', () => { const viewMode = 1; });\n",
        "src/db/users.ts": "export const users = [];\n",
    })
    chosen = find_sources(repo, PROBLEM, PROFILE)
    assert list(chosen)[:2] == ["src/stores/ui.store.ts", "src/components/Header.tsx"]
    assert "src/stores/ui.store.test.ts" not in chosen  # test files are left out
    assert "src/db/users.ts" in chosen  # a stem match only fills the room that is left


def test_find_sources_includes_a_path_written_in_the_problem(tmp_path):
    repo = _repo(tmp_path, {"src/a/Thing.tsx": "export const x = 1;\n", "src/stores/ui.store.ts": STORE})
    chosen = find_sources(repo, "Edit src/a/Thing.tsx so the view mode starts as card.", PROFILE)
    assert list(chosen)[0] == "src/a/Thing.tsx"
    assert chosen["src/a/Thing.tsx"] == []  # no matching lines: the whole file


def test_source_excerpts_shows_the_lines_around_the_match(tmp_path, monkeypatch):
    monkeypatch.setattr(code_sources, "WINDOW", 1)
    repo = _repo(tmp_path, {"src/stores/ui.store.ts": STORE})
    text = source_excerpts(repo, PROBLEM, PROFILE)
    assert text.startswith(HEADING)
    assert "--- src/stores/ui.store.ts" in text
    assert "8:       viewMode: 'list'," in text
    assert "..." in text  # lines far from any match are left out
    assert "import { create }" not in text


def test_source_excerpts_respects_the_character_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(code_sources, "MAX_CHARS", 120)
    repo = _repo(tmp_path, {"src/stores/ui.store.ts": STORE, "src/components/Header.tsx": HEADER})
    text = source_excerpts(repo, PROBLEM, PROFILE)
    assert len(text) <= 120 + len(HEADING) + 2


def test_source_excerpts_is_empty_when_nothing_matches_or_no_profile(tmp_path):
    repo = _repo(tmp_path, {"src/a.ts": "export const a = 1;\n"})
    assert source_excerpts(repo, PROBLEM, PROFILE) == ""
    assert source_excerpts(repo, PROBLEM, None) == ""


def test_source_excerpts_never_raises_outside_a_git_repo(tmp_path):
    assert source_excerpts(tmp_path / "missing", PROBLEM, PROFILE) == ""
