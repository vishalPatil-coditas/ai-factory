import subprocess

from factory.agents.analyst import RULES_CAP_CHARS, build_context, collect_rules, example_test
from factory.stacks import BUILTIN
from tests.fakes import FakeLLM

PY = BUILTIN["python-pytest"]
NODE = BUILTIN["node-vitest"]


def _commit(repo, message):
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "--no-verify", "-m", message], cwd=repo, check=True, capture_output=True
    )


def test_build_context_indexes_symbols(mini_repo, tmp_path):
    llm = FakeLLM({"analyst": ["Conventions: plain functions. Test command: pytest", "unused"]})
    cache = tmp_path / "cache"
    out = build_context(mini_repo, llm, cache, PY)
    assert "def add(a, b)" in out
    assert "Conventions: plain functions" in out
    symbols = out.split("## Symbols")[1].split("## Stack")[0]
    assert "def test_add" not in symbols  # tests are not indexed (the example test file is a separate section)
    assert llm.calls == [("cheap", "analyst")]

    again = build_context(mini_repo, llm, cache, PY)
    assert again == out
    assert len(llm.calls) == 1
    assert len(list(cache.glob("*.md"))) == 1


def test_build_context_skips_tests_and_unparsable(mini_repo, tmp_path):
    (mini_repo / "broken.py").write_text("def (:\n", encoding="utf-8")
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "test_thing.py").write_text("def thing_case(): pass\n", encoding="utf-8")
    (mini_repo / "pkg" / "thing_test.py").write_text("def other_thing(): pass\n", encoding="utf-8")
    (mini_repo / "pkg" / "mod.py").write_text(
        "class Foo:\n    def run(self, x: int) -> int: ...\n    def _hidden(self): ...\n\n"
        "def _private(): ...\n",
        encoding="utf-8",
    )
    _commit(mini_repo, "more")
    out = build_context(mini_repo, FakeLLM({"analyst": ["summary"]}), tmp_path / "cache", PY)
    assert "class Foo" in out
    assert "def run(self, x: int) -> int" in out
    assert "_hidden" not in out and "_private" not in out
    assert "thing_case" not in out and "other_thing" not in out
    assert "could not parse" in out.lower()
    assert out.rstrip().endswith("summary")


def test_index_capped_at_300_lines(mini_repo, tmp_path):
    (mini_repo / "big.py").write_text(
        "".join(f"def f{i}(): ...\n" for i in range(500)), encoding="utf-8"
    )
    _commit(mini_repo, "big")
    out = build_context(mini_repo, FakeLLM({"analyst": ["s"]}), tmp_path / "c", PY)
    assert "def f0()" in out
    assert "def f499()" not in out


def _node_repo(tmp_path):
    repo = tmp_path / "node repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "cart.ts").write_text(
        "export class Cart {\n  add(x: number): void {}\n}\n"
        "export function add(a: number, b: number): number {\n  return a + b;\n}\n"
        "function hidden() {}\n",
        encoding="utf-8",
    )
    (repo / "src" / "cart.test.ts").write_text(
        "import { add } from './cart';\ntest('adds', () => { expect(add(1, 2)).toBe(3); });\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    _commit(repo, "init")
    return repo


def test_symbol_index_typescript(tmp_path):
    repo = _node_repo(tmp_path)
    out = build_context(repo, FakeLLM({"analyst": ["sum"]}), tmp_path / "c", NODE)
    symbols = out.split("## Symbols")[1].split("## Stack")[0]
    assert "export function add(a: number, b: number): number" in symbols
    assert "export class Cart" in symbols
    assert "src/cart.ts:" in symbols
    assert "src/cart.test.ts:" not in symbols
    assert "## Stack" in out and NODE.name in out and "vitest" in out
    assert "## Example test file" in out
    assert "src/cart.test.ts" in out.split("## Example test file")[1]


def test_symbol_patterns_without_a_group_do_not_crash(tmp_path):
    # run 20261211-212801: a guessed setup's patterns had no capture group -> IndexError: no such group
    repo = _node_repo(tmp_path)
    guessed = NODE.model_copy(update={"symbol_patterns": [
        r"\bexport\s+(?:default\s+)?(?:function|class|const|let|var)\b",
        r"\bmodule\.exports\b",
    ]})
    out = build_context(repo, FakeLLM({"analyst": ["sum"]}), tmp_path / "c", guessed)
    symbols = out.split("## Symbols")[1].split("## Stack")[0]
    assert "export function add(a: number, b: number): number {" in symbols  # the whole line
    assert "export class Cart" in symbols


def test_an_invalid_symbol_pattern_is_skipped(tmp_path):
    repo = _node_repo(tmp_path)
    guessed = NODE.model_copy(update={"symbol_patterns": ["(", r"^export\s+(class\s+\w+)"]})
    out = build_context(repo, FakeLLM({"analyst": ["sum"]}), tmp_path / "c", guessed)
    symbols = out.split("## Symbols")[1].split("## Stack")[0]
    assert "export class Cart" not in symbols and "class Cart" in symbols


def test_context_cache_key_includes_profile(mini_repo, tmp_path):
    cache = tmp_path / "cache"
    llm = FakeLLM({"analyst": ["one", "two"]})
    build_context(mini_repo, llm, cache, PY)
    build_context(mini_repo, llm, cache, NODE)
    assert len(llm.calls) == 2
    names = sorted(p.name for p in cache.glob("*.md"))
    assert len(names) == 2
    assert names[0].endswith("-node-vitest.md") and names[1].endswith("-python-pytest.md")


def test_analyst_prompt_is_stack_neutral():
    from factory import prompts

    text = prompts.load("analyst", deterministic="X")
    assert "pytest" not in text.lower() and "Python" not in text


def _write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_collect_rules_order_and_cap(mini_repo, tmp_path):
    rules = tmp_path / "rules"
    _write(rules, "potato.md", "login uses Potato")
    _write(mini_repo, "CONTRIBUTING.md", "contrib text")
    _write(mini_repo, "AGENTS.md", "agents text")
    _write(mini_repo, ".cursor/rules/style.mdc", "cursor style")
    _write(mini_repo, "docs/api/coding-standards.md", "standards text")
    _write(mini_repo, "docs/unrelated.md", "NOT A RULE")
    _commit(mini_repo, "rules")
    out = collect_rules(mini_repo, rules)
    order = [out.index(x) for x in ("login uses Potato", "agents text", "cursor style", "contrib text", "standards text")]
    assert order == sorted(order)
    assert "### AGENTS.md\nagents text" in out
    assert "NOT A RULE" not in out
    assert "[rules truncated]" not in out

    _write(mini_repo, "AGENTS.md", "A" * (RULES_CAP_CHARS * 2))
    _commit(mini_repo, "big")
    big = collect_rules(mini_repo, rules)
    assert big.rstrip().endswith("[rules truncated]")
    assert len(big) <= RULES_CAP_CHARS + 100
    assert "login uses Potato" in big  # factory rules come first and survive the cap


def test_collect_rules_empty(mini_repo, tmp_path):
    assert collect_rules(mini_repo, None) == ""
    assert collect_rules(mini_repo, tmp_path / "missing") == ""
    assert collect_rules(tmp_path / "not-a-repo", None) == ""


def test_example_test_picks_existing_file(mini_repo, tmp_path):
    out = example_test(mini_repo, PY)
    assert out.startswith("tests/test_calc.py")
    assert "def test_add()" in out
    _write(mini_repo, "tests/test_big.py", "".join(f"def test_{i}():\n    pass\n" for i in range(200)))
    _commit(mini_repo, "big test")
    assert example_test(mini_repo, PY).startswith("tests/test_calc.py")  # smallest wins
    assert len(example_test(mini_repo, PY, max_lines=3).splitlines()) <= 4
    assert example_test(mini_repo, NODE) == ""


def test_collect_rules_skips_rules_dir_readme(mini_repo, tmp_path):
    rules = tmp_path / "rules"
    _write(rules, "README.md", "HOW TO USE THIS FOLDER")
    _write(rules, "standards.md", "use snake_case")
    out = collect_rules(mini_repo, rules)
    assert "use snake_case" in out
    assert "HOW TO USE THIS FOLDER" not in out


def test_build_context_cache_name_is_safe_for_odd_profile_names(mini_repo, tmp_path):
    # an LLM-proposed profile name such as "python/unittest" must not make the cache write fail
    profile = PY.model_copy(update={"name": "python/unit:test"})
    cache = tmp_path / "cache"
    out = build_context(mini_repo, FakeLLM({"analyst": ["summary"]}), cache, profile)
    assert "def add(a, b)" in out
    [written] = list(cache.iterdir())
    assert written.is_file() and "/" not in written.name and ":" not in written.name
    again = build_context(mini_repo, FakeLLM({"analyst": []}), cache, profile)  # served from the cache
    assert again == out


def test_example_test_prefers_a_test_from_the_same_package(mini_repo):
    # TaskFlow: server/ is CommonJS and client/ an ES module; a client feature must get a client example.
    _write(mini_repo, "server/test/test_a.py", "def test_a():\n    pass\n")
    _write(mini_repo, "client/test/test_long_client.py", "def test_b():\n    pass\n" + "# padding\n" * 20)
    _commit(mini_repo, "two packages")
    assert example_test(mini_repo, PY).startswith("server/test/test_a.py")  # smallest, with no hint
    assert example_test(mini_repo, PY, near=["client/src/Sidebar.py"]).startswith("client/test/test_long_client.py")
    assert example_test(mini_repo, PY, near=["server/src/app.py"]).startswith("server/test/test_a.py")
    assert example_test(mini_repo, PY, near=["docs/x.md"]).startswith("server/test/test_a.py")  # no folder in common


def test_a_rule_about_a_library_applies_only_to_a_repo_that_uses_it(mini_repo, tmp_path):
    # run 20261211-222201: the Sunset UI rules sent a repo without Sunset to a private package registry
    rules = tmp_path / "rules"
    _write(rules, "sunset.md", "<!-- factory: only-if-repo-uses @acme/sunset-ui -->\nUSE SUNSET")
    _write(rules, "potato.md", "login uses Potato")
    out = collect_rules(mini_repo, rules)
    assert "USE SUNSET" not in out and "login uses Potato" in out
    _write(mini_repo, "client/package.json", '{"dependencies": {"@acme/sunset-ui": "^1.0.0"}}')
    _commit(mini_repo, "sunset")
    assert "USE SUNSET" in collect_rules(mini_repo, rules)


def test_related_tests_shows_existing_tests_of_what_the_feature_touches(mini_repo):
    # run 20261212-005002: 12 tests fixed the nav order and the Test Writer never saw them
    from factory.agents.analyst import related_tests

    _write(mini_repo, "src/Sidebar.jsx", "export const navItems = []\n")
    _write(mini_repo, "tests/test_nav_order.py", "def test_order():\n    assert navItems == ['Dashboard', 'Tasks']\n")
    _write(mini_repo, "tests/test_words.py", "def test_words():\n    assert 'Tasks' in page\n")
    _commit(mini_repo, "nav")
    out = related_tests(mini_repo, PY, ["src/Topbar.jsx"], ["navItems", "Tasks"], skip="tests/test_calc.py")
    assert "File: tests/test_nav_order.py" in out and "['Dashboard', 'Tasks']" in out
    assert "test_words" not in out  # one plain word is not enough
    assert "test_calc" not in out
    assert related_tests(mini_repo, PY, ["src/Other.jsx"], []) == ""


def test_rules_get_the_sunset_package_name_the_repo_uses(mini_repo, tmp_path):
    rules = tmp_path / "rules"
    _write(rules, "sunset.md", 'import { Button } from "{{SUNSET_PACKAGE}}"')
    out = collect_rules(mini_repo, rules)  # no Sunset package in the repo: the plain name
    assert 'from "sunset-ui"' in out and "{{SUNSET_PACKAGE}}" not in out
    _write(mini_repo, "package.json", '{"dependencies": {"@acme/sunset-ui": "^1.0.0"}}')
    _commit(mini_repo, "sunset")
    out = collect_rules(mini_repo, rules)
    assert 'from "@acme/sunset-ui"' in out and "{{SUNSET_PACKAGE}}" not in out


def test_a_saved_spec_is_not_a_rules_file(mini_repo):
    """A run id ends with the problem file's name, so a spec can match `docs/**/*standard*`."""
    folder = mini_repo / "docs" / "specs"
    folder.mkdir(parents=True)
    (folder / "20261224-100000-coding-standards.spec.md").write_text("# Spec\nold plan\n", encoding="utf-8")
    (folder / "coding-standards.md").write_text("use tabs\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=mini_repo, check=True)
    rules = collect_rules(mini_repo, None)
    assert "use tabs" in rules and "old plan" not in rules
