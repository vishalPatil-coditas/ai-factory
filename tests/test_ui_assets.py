"""Static checks on the control screen files in ui/ (no browser needed)."""

import re
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "ui"
FILES = ("index.html", "app.js", "app.css")

# Task 13 routes: the literals app.js may use as /api/ prefixes, and the per-run suffixes it may append.
API_PREFIXES = {"/api/active", "/api/runs", "/api/runs/"}
RUN_SUFFIXES = {"", "events", "status.md", "report.md", "answers", "stop", "resume"}


def read(name: str) -> str:
    return (UI / name).read_text(encoding="utf-8")


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", text)


def test_files_exist():
    for name in FILES:
        assert (UI / name).is_file(), name


def test_index_references_app_js_and_css():
    html = read("index.html")
    assert re.search(r'<link[^>]+href="/app\.css"', html)
    assert re.search(r'<script[^>]+src="/app\.js"', html)


def test_app_js_uses_only_known_routes():
    js = strip_comments(read("app.js"))
    literals = re.findall(r"""["'`](/api/[^"'`\s]*)["'`]""", js)
    assert literals, "app.js should call the API"
    for lit in literals:
        assert lit.split("?")[0] in API_PREFIXES, lit
    suffixes = re.findall(r"""runUrl\([^,()]+(?:\([^)]*\))?,\s*["'`]([^"'`]*)["'`]""", js)
    assert suffixes, "app.js should call per-run routes through runUrl(id, suffix)"
    for s in suffixes:
        assert s.split("?")[0] in RUN_SUFFIXES, s


def test_posts_send_json_content_type():
    js = read("app.js")
    assert "application/json" in js


def test_no_innerhtml_with_data():
    js = read("app.js")
    assert not re.search(r"innerHTML\s*[+]?=", js)
    assert "insertAdjacentHTML" not in js and "document.write" not in js


def test_no_external_urls():
    for name in FILES:
        text = strip_comments(read(name))
        assert not re.search(r"https?://", text), name


def test_no_window_confirm():
    js = read("app.js")
    assert not re.search(r"\b(window\.)?(confirm|alert|prompt)\s*\(", js)


def test_new_run_form_fields_and_stack_list():
    js = read("app.js")
    for name in ("python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
                 "rust-cargo", "ruby-rspec"):
        assert f'"{name}"' in js, name
    for field in ("problem", "repo", "ref", "stack", "test_cmd", "coder", "push", "team", "no_questions"):
        assert field in js, field


def test_polled_lists_are_not_rerendered_when_unchanged():
    """Re-attaching nodes every poll drops keyboard focus; the answer panel and runs list must skip unchanged renders."""
    js = read("app.js")
    assert "shownQuestions" in js and "order !== shownQuestions" in js
    assert "key === shown" in js
    # questionsBody is only rebuilt behind the guard (the empty message and the card list), never bare
    for m in re.finditer(r"questionsBody\.replaceChildren", js):
        before = js[max(0, m.start() - 160):m.start()]
        assert "shownQuestions" in before, "questionsBody.replaceChildren must sit behind the shownQuestions guard"


def test_runs_list_resets_render_guard_after_failed_poll():
    """After a failed poll the warning replaces the table; the guard must be cleared or the table never returns."""
    js = read("app.js")
    m = re.search(r"catch \(err\) \{\s*if \(alive\) \{(.*?)\n      \}\n    \}", js, flags=re.S)
    assert m, "runs list load() catch block not found"
    assert "shown = null" in m.group(1)
    assert m.group(1).index("shown = null") < m.group(1).index("replaceChildren")


def test_questions_empty_state_uses_unique_sentinel():
    js = read("app.js")
    assert 'shownQuestions !== ""' not in js and 'shownQuestions = ""' not in js
    assert "NO_QUESTIONS" in js
