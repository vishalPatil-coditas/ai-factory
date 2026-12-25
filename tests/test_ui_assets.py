"""Static checks on the control screen files in ui/ (no browser needed)."""

import re
from urllib.parse import urlparse
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui"
FILES = ("index.html", "app.js", "app.css", "flow.js", "flow.css")
SCRIPTS = ("app.js", "flow.js")

# Task 13 routes: the literals app.js may use as /api/ prefixes, and the per-run suffixes it may append.
API_PREFIXES = {"/api/active", "/api/runs", "/api/runs/"}
RUN_SUFFIXES = {"", "events", "status.md", "report.md", "answers", "change", "stop", "resume", "workflow", "approval"}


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


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_innerhtml_with_data(name):
    js = read(name)
    assert not re.search(r"innerHTML\s*[+]?=", js)
    assert "insertAdjacentHTML" not in js and "document.write" not in js


# The brand fonts (Urbanist, Inter) are the only thing the control screen loads from outside; offline it falls back
# to the system fonts. Nothing else may be fetched from, or sent to, another host.
FONT_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}
# XML namespace names are identifiers that are never fetched (createElementNS needs the SVG one).
NAMESPACES = {"http://www.w3.org/2000/svg"}


def test_no_external_urls_except_the_brand_fonts():
    for name in FILES:
        text = strip_comments(read(name))
        for url in re.findall(r"https?://[^\s\"'<>)]+", text):
            if url in NAMESPACES:
                continue
            assert url.startswith("https://") and urlparse(url).hostname in FONT_HOSTS, (name, url)


def test_brand_fonts_are_linked():
    html = read("index.html")
    assert "fonts.googleapis.com/css2?family=Inter" in html and "Urbanist" in html


def test_no_window_confirm():
    js = read("app.js")
    assert not re.search(r"\b(window\.)?(confirm|alert|prompt)\s*\(", js)


def test_new_run_form_fields_and_stack_list():
    js = read("app.js")
    for name in ("python-pytest", "node-jest", "node-vitest", "java-maven", "java-gradle", "go", "dotnet",
                 "rust-cargo", "ruby-rspec"):
        assert f'"{name}"' in js, name
    for field in ("problem", "repo", "ref", "stack", "test_cmd", "coder", "push", "merge", "deploy", "team",
                  "no_questions", "approval"):
        assert field in js, field
    assert "Merge when checks pass" in js and "Deploy after merge" in js


def test_merge_and_deploy_checkboxes_depend_on_their_prerequisites():
    js = read("app.js")
    assert "merge.checked = false" in js and "deploy.checked = false" in js
    assert "merge.disabled = !push.checked" in js and "deploy.disabled = !merge.checked" in js


def test_run_view_shows_the_delivery_lines_with_safe_links():
    js = read("app.js")
    assert "run.delivery" in js and "function deliveryLines" in js
    assert 'protocol !== "https:"' in js  # a link is only made for an https url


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


def test_js_delivery_lines_match_the_python_ones():
    """app.js mirrors reporter.delivery_lines; run the JS one under node on the same inputs (skipped without node)."""
    import json
    import shutil
    import subprocess

    from factory.reporter import delivery_lines

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    js = read("app.js")
    source = js[js.index("function deliveryLines"):js.index("function safeLink")]
    url = "https://github.com/acme/shop/pull/12"
    infos = [
        {"build": None, "pr": None, "pr_review": None, "checks": None, "merge": None, "deploy": None},
        {"build": {"status": "passed", "cmd": ["npm", "run", "build"]}, "pr": {"ok": True, "number": 12, "url": url, "draft": True},
         "pr_review": {"ok": True}, "checks": {"result": "passed", "failed": []},
         "merge": {"ok": True, "sha": "abcdef1234"}, "deploy": {"ok": True, "url": "https://x/run/1"}},
        {"build": {"status": "not_checked", "cmd": []}, "pr": {"ok": False, "skipped": True, "reason": "push failed"},
         "pr_review": {"ok": False, "error": "HTTP 422"}, "checks": {"result": "failed", "failed": ["ci", "lint"]},
         "merge": {"ok": False, "blocked": ["a", "b"]}, "deploy": {"ok": False, "reason": "not merged"}},
        {"build": {"status": "failed", "cmd": ["mvn", "package"]}, "pr": {"ok": False, "error": "HTTP 401"},
         "pr_review": None, "checks": {"result": "timeout"}, "merge": {"ok": False, "reason": "no pull request"},
         "deploy": {"ok": False, "conclusion": "failure"}},
        {"build": None, "pr": {"ok": True, "number": 4, "url": "", "draft": False}, "pr_review": None, "checks": {"result": "none"},
         "merge": {"ok": True}, "deploy": None},
    ]
    script = source + "\nconst infos = " + json.dumps(infos) + ";\n" + (
        "console.log(JSON.stringify(infos.map((i) => deliveryLines(i).map((l) => "
        "l.text + (l.url || l.alt ? ' ' + (l.url || l.alt) : '') + (l.suffix || '')))));")
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60, check=True)
    assert json.loads(result.stdout) == [delivery_lines(i) for i in infos]


def test_index_loads_the_workflow_graph_before_app_js():
    html = read("index.html")
    assert re.search(r'<link[^>]+href="/flow\.css"', html)
    assert html.index('src="/flow.js"') < html.index('src="/app.js"')


def test_flow_js_makes_no_requests_and_exports_flowgraph():
    """flow.js is a generic renderer: app.js fetches the data, flow.js only draws it."""
    js = strip_comments(read("flow.js"))
    assert "window.FlowGraph = FlowGraph" in js
    assert "fetch(" not in js and "XMLHttpRequest" not in js and "/api/" not in js


def test_run_view_has_the_workflow_panel():
    js = read("app.js")
    assert "function workflowPanel" in js and 'runUrl(runId, "workflow"' in js
    assert "wf.pull()" in js  # polled with the rest of the run view
    assert "res.text !== st.shown" in js  # an unchanged graph is not re-rendered


def test_workflow_animations_respect_reduced_motion():
    css = read("flow.css")
    assert "prefers-reduced-motion" in css and "animation: none" in css
    assert "prefers-reduced-motion" in read("flow.js")  # no travelling dots either


def test_workflow_has_light_and_dark_themes():
    css = read("flow.css")
    assert ".wf-card[data-theme=dark]" in css
    assert "prefers-color-scheme: dark" in read("app.js")


def run_js(start: str, end: str, expression: str):
    """Evaluate one expression against the functions of app.js between two markers (skipped without node)."""
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    js = read("app.js")
    source = js[js.index(start):js.index(end)]
    result = subprocess.run([node, "-e", f"{source}\nconsole.log(JSON.stringify({expression}));"], capture_output=True,
                            text=True, encoding="utf-8", timeout=60, check=True)
    return json.loads(result.stdout)


def approval_box(size, skip_questions, choice=None):
    import json
    return run_js("function approvalBox", "/* What the plan card says",
                  f"approvalBox({json.dumps(size)}, {json.dumps(skip_questions)}, {json.dumps(choice)})")


def test_new_run_asks_for_approval_by_default_and_not_when_questions_are_skipped():
    assert approval_box("standard", False) == {"checked": True, "disabled": False}
    assert approval_box("standard", True) == {"checked": False, "disabled": True}
    js = read("app.js")
    assert "approval: approval.checked" in js and "approvalBox(size.value, noQuestions.checked, approvalChoice)" in js


def test_the_approval_box_follows_the_size_until_a_person_ticks_it():
    assert approval_box("fix", False)["checked"] is False
    assert approval_box("large", False)["checked"] is True
    assert approval_box("fix", False, True)["checked"] is True
    assert approval_box("large", False, False)["checked"] is False


def test_skipping_questions_does_not_switch_the_approval_of_a_large_run_off():
    """The box stays ticked, so the server refuses the start; only a person unticking it lets the run go without."""
    assert approval_box("large", True) == {"checked": True, "disabled": False}
    assert approval_box("large", True, False) == {"checked": False, "disabled": False}


def test_the_size_choices_match_the_factory():
    from factory.sizes import SIZES
    js = read("app.js")
    choices = run_js("const SIZES", "const RUN_BUDGET_S", "SIZES")
    assert list(choices) == list(SIZES) and 'id: "f-size"' in js and "size: size.value" in js
    for name, hours in (("fix", "1 hour"), ("large", "6 hours")):
        assert hours in choices[name] and SIZES[name]["run_budget_s"] == int(hours[0]) * 3600
    assert "one feature" in choices["fix"] and f"{SIZES['large']['max_features']} features" in choices["large"]


def test_run_view_sends_the_digest_of_the_plan_that_was_read():
    js = read("app.js")
    assert 'runUrl(id, "approval")' in js
    assert "digest: shownPlan" in js  # the plan on the page, not the newest one the server has


def test_plan_text_and_note_survive_polls():
    """Re-writing the plan every poll would drop a selection in it; the note must outlive a poll too."""
    js = read("app.js")
    assert "req.digest !== shownPlan" in js
    for m in re.finditer(r"planPre\.textContent\s*=|planNote\.value\s*=", js):
        before = js[max(0, m.start() - 200):m.start()]
        assert "shownPlan" in before or "res.ok" in before, "the plan and the note only change with the plan or a send"


def approval_state(request, running):
    import json
    return run_js("function approvalState", "function humanInputText",
                  f"approvalState({json.dumps(request)}, {json.dumps(running)})")


def test_approval_state_says_what_the_person_can_do():
    opened = {"digest": "a", "round": 1, "state": "open", "decision": None}
    assert approval_state(None, True) is None
    waiting = approval_state(opened, True)
    assert waiting["open"] and waiting["label"] == "waiting"
    stopped = approval_state(opened, False)
    assert stopped["open"] and "Resume" in stopped["text"]
    saved = {**opened, "decision": {"action": "approve", "note": "", "by": ""}}
    assert not approval_state(saved, True)["open"] and "Resume" not in approval_state(saved, True)["text"]
    assert not approval_state(saved, False)["open"] and "Resume" in approval_state(saved, False)["text"]
    for state, label in (("approve", "approved"), ("change", "changes asked for"), ("expired", "not approved")):
        closed = approval_state({**opened, "state": state}, True)
        assert not closed["open"] and closed["label"] == label


def test_human_input_text_counts_decisions_like_the_report():
    import json

    from factory.reporter import human_input_line
    infos = [{"answered": [], "defaulted": 0, "resumes": 0}, {"answered": [], "defaulted": 0, "resumes": 0, "decisions": 1},
             {"answered": ["q1"], "defaulted": 1, "resumes": 2, "decisions": 2}]
    got = run_js("function humanInputText", "/* The delivery end", f"{json.dumps(infos)}.map(humanInputText)")
    assert got == [human_input_line(i) for i in infos]


def test_a_skipped_feature_has_its_own_badge():
    known = re.search(r"FEATURE_STATUSES = \[(.*?)\]", read("app.js")).group(1)
    assert '"skipped"' in known and ".chip.skipped" in read("app.css")


def test_feature_note_says_what_is_needed_and_why_it_was_skipped():
    features = ('[{needs: ["f1", "f2"]}, {status: "skipped", needs: ["f1"], reason: "needs f1, which failed"}, '
                '{status: "pending"}, {status: "done", needs: ["f1"]}]')
    assert run_js("function featureNote", "function humanInputText", f"{features}.map(featureNote)") == [
        "needs f1, f2", "needs f1, which failed", "", "needs f1"]
