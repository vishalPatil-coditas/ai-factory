# Trial Software Factory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python CLI (`factory run`, `factory eval`) that takes a feature request and the TinyDB practice repo, runs the 7-agent pipeline on Groq open models through a LiteLLM proxy, and ends on a green, checkpointed working copy plus a report.

**Architecture:** A deterministic orchestrator (`factory/orchestrator.py`) calls LLM agents through one `LLMClient` that only talks to the LiteLLM proxy. The Coder sits behind a `CoderAdapter` with OpenHands (default) and Aider implementations, each run as a subprocess without the real key. A pure-script Verifier decides green; git commits mark checkpoints; a separate Reporter process writes `status.json` on a timer.

**Tech Stack:** Python 3.12 (uv), pydantic 2, openai (client only), openhands-sdk/openhands-tools 1.67.0, LiteLLM proxy (uv tool), aider-chat 0.86.x (uv tool), pytest + pytest-cov + pyyaml, git.

**Spec:** `docs/superpowers/specs/2026-12-09-trial-software-factory-design.md`

## Global Constraints

- Python 3.12 via `uv python install 3.12`; project `requires-python = ">=3.12,<3.13"`.
- `openhands-sdk==1.67.0` and `openhands-tools==1.67.0` in the project env. LiteLLM proxy (`uv tool install "litellm[proxy]"`) and Aider (`uv tool install --python 3.12 aider-chat`) are separate uv tools, never project dependencies.
- Every model call goes to `http://localhost:4000` with the dummy key `sk-factory-local`, using aliases: `planner` and `coder` → `groq/openai/gpt-oss-120b`, `reviewer` → `groq/qwen/qwen3.8-27b`, `cheap` → `groq/openai/gpt-oss-20b`.
- `GROQ_API_KEY` is read only by `factory proxy` (from `.env`). It is removed from every other subprocess environment and never written to any log.
- Runs live in `runs_root = "C:/Gen AI/factory-runs"` (configurable), never inside this repo.
- Practice target: `workspace/tinydb`, a clone of `https://github.com/msiemens/tinydb` checked out at tag `v4.9.0`.
- Limits: fix-loop cap 5; Test Writer repairs 2; JSON-validation retries 3; proxy 429 retries 5 with backoff; Reporter interval 60 s; per-coder-call timeout 900 s. All in `factory.toml`.
- All subprocess calls take argument lists (paths contain spaces: `C:\Gen AI\...`). Run copies set `core.autocrlf=false`.
- Commits: `git commit --no-verify`, message only, no attribution trailers.
- Unit tests never call the network: they use `FakeLLM` and `FakeCoder` from `tests/fakes.py`.

## Review Focus

1. **Paths with spaces** (`C:\Gen AI\factory-runs`): every git and pytest call must work there. Pinned by `test_create_run_in_path_with_spaces` (Task 3).
2. **pytest crashes or produces no junit file** (syntax error in a source file, import error in conftest): this must count as red, never as "0 failed = green". Pinned by `test_run_tests_import_error_is_red` (Task 4).
3. **Coder sneaks in a new test file** (e.g. `tests/test_extra.py` or `tinydb/test_x.py`) or edits `pytest.ini`: this is a protected-file violation. Pinned by `test_protected_new_test_file_anywhere` (Task 4).
4. **Proxy not running:** `factory run` must fail in under 5 s with "LiteLLM proxy not reachable at http://localhost:4000 — run `uv run factory proxy`", not after minutes of retries. Pinned by `test_preflight_proxy_down` (Task 2).
5. **Planner returns paths outside the repo** (`../x.py`, absolute paths) or zero tasks: rejected by schema validation and retried. Pinned by `test_plan_rejects_escaping_paths` (Task 5).

---

### Task 1: Project skeleton, config, proxy and practice repo setup

**Files:**
- Create: `pyproject.toml`, `factory.toml`, `litellm.yaml`, `.env.example`, `factory/__init__.py`, `factory/config.py`, `factory/cli.py`, `tests/__init__.py`, `tests/test_config.py`, `README.md`

**Interfaces:**
- Produces: `Settings` (pydantic) with fields `runs_root: Path`, `target_repo: Path`, `proxy_url: str`, `proxy_key: str`, `coder: Literal["openhands","aider"]`, `fix_loop_cap: int`, `test_writer_repairs: int`, `json_retries: int`, `reporter_interval_s: int`, `coder_timeout_s: int`, `test_cmd: list[str]`, `lint_cmd: list[str]`, `checklist: Path`; `load_settings(path: Path = Path("factory.toml")) -> Settings` (relative paths resolved against the toml's folder; `"{python}"` in `test_cmd` replaced by `sys.executable`).
- Produces CLI entry point `factory = "factory.cli:main"` with subcommands `setup`, `proxy` (later tasks add `run`, `eval`, `ui`).

- [ ] **Step 1: Install toolchain**

Run: `uv python install 3.12; uv tool install "litellm[proxy]"; uv tool install --python 3.12 aider-chat`
Expected: `litellm --version` and `aider --version` both print versions.

- [ ] **Step 2: Write the failing test** in `tests/test_config.py`

```python
def test_load_settings_defaults(tmp_path):
    (tmp_path / "factory.toml").write_text('runs_root = "runs"\ntarget_repo = "workspace/tinydb"\n')
    s = load_settings(tmp_path / "factory.toml")
    assert s.runs_root == tmp_path / "runs"
    assert s.proxy_url == "http://localhost:4000"
    assert s.proxy_key == "sk-factory-local"
    assert s.coder == "openhands"
    assert (s.fix_loop_cap, s.test_writer_repairs, s.json_retries) == (5, 2, 3)
    assert s.test_cmd[0] == sys.executable

def test_load_settings_rejects_unknown_coder(tmp_path):
    (tmp_path / "factory.toml").write_text('coder = "devin"\n')
    with pytest.raises(ValidationError):
        load_settings(tmp_path / "factory.toml")
```

- [ ] **Step 3: Run to verify it fails** — `uv run pytest tests/test_config.py -v` → FAIL (import error).

- [ ] **Step 4: Implement** `pyproject.toml` (deps: `pydantic>=2`, `openai>=1.50`, `openhands-sdk==1.67.0`, `openhands-tools==1.67.0`; dev group: `pytest`, `pytest-cov`, `pyyaml`, `ruff`), `factory/config.py`, and `factory.toml` with the Global Constraints values and `test_cmd = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider"]`, `lint_cmd = []`.

- [ ] **Step 5: Run to verify it passes** — `uv run pytest tests/test_config.py -v` → 2 passed.

- [ ] **Step 6: Implement `factory setup` and `factory proxy`** in `factory/cli.py` (argparse).
  - `setup`: if `workspace/tinydb` is missing, `git clone` it and `git checkout v4.9.0`; then run TinyDB's suite with `test_cmd` and print the pass count.
  - `proxy`: read `.env` (simple `KEY=VALUE` parser), start `litellm --config litellm.yaml --port 4000` with `GROQ_API_KEY` added to the child env only.
  - `litellm.yaml`: the four aliases from Global Constraints with `api_key: os.environ/GROQ_API_KEY`, `litellm_settings: {num_retries: 5, request_timeout: 120}`, `general_settings: {master_key: sk-factory-local}`.

- [ ] **Step 7: Verify setup and proxy by hand**
  - Run: `uv run factory setup` → TinyDB suite green (all passed, 0 failed).
  - In a second terminal: `uv run factory proxy`.
  - Then: `curl http://localhost:4000/v1/chat/completions -H "Authorization: Bearer sk-factory-local" -H "Content-Type: application/json" -d '{"model":"cheap","messages":[{"role":"user","content":"say ok"}]}'` → a JSON reply containing a message.
  - Repeat the curl for `planner` and `reviewer`.

- [ ] **Step 8: Commit** — `git add -A; git commit --no-verify -m "Add project skeleton, config, proxy and setup commands"` (confirm `.env` is not staged).

---

### Task 2: Run log and LLM client

**Files:**
- Create: `factory/events.py`, `factory/llm.py`, `factory/errors.py`, `tests/fakes.py`, `tests/test_llm.py`, `tests/test_events.py`

**Interfaces:**
- Consumes: `Settings` (Task 1).
- Produces:
  - `class FactoryError(Exception)` in `factory/errors.py`.
  - `class RunLog: __init__(self, path: Path)`, `log(self, agent: str, kind: str, **fields) -> None` (appends one JSON line with `ts`, `agent`, `kind`, fields; strips any value containing `gsk_`), `read(self) -> list[dict]`.
  - `class LLMClient(ABC)`:
    - `complete(self, alias: str, messages: list[dict], agent: str) -> str` (abstract).
    - `complete_json(self, alias: str, messages: list[dict], schema: type[T], agent: str, retries: int = 3) -> T`. Asks for JSON only, strips ``` fences, validates with `schema.model_validate_json`. On a parse or validation error it appends the error as a user message and retries. Raises `FactoryError` after `retries` failures.
  - `class ProxyLLM(LLMClient): __init__(self, settings: Settings, log: RunLog)`. Uses the `openai.OpenAI(base_url=proxy_url + "/v1", api_key=proxy_key, timeout=180)` client and logs `kind="llm_call"` with `alias`, `prompt_tokens`, `completion_tokens`, `latency_s`, `ok`.
  - `preflight(settings: Settings) -> None`: GET `{proxy_url}/health/liveliness` with a 3 s timeout. Raises `FactoryError` with the exact message from Review Focus item 4.
  - `tests/fakes.py`: `FakeLLM(LLMClient)` with `__init__(self, replies: dict[str, list[str]])`, which pops replies per `agent`, and `calls: list[tuple[str,str]]`.

- [ ] **Step 1: Write failing tests**

```python
def test_complete_json_retries_then_succeeds():
    llm = FakeLLM({"planner": ["not json", '{"name": "x"}']})
    out = llm.complete_json("planner", [{"role": "user", "content": "go"}], Named, agent="planner")
    assert out.name == "x" and len(llm.calls) == 2

def test_complete_json_gives_up():
    llm = FakeLLM({"planner": ["bad"] * 3})
    with pytest.raises(FactoryError):
        llm.complete_json("planner", [], Named, agent="planner", retries=3)

def test_complete_json_strips_fences():
    llm = FakeLLM({"planner": ['```json\n{"name": "y"}\n```']})
    assert llm.complete_json("planner", [], Named, agent="planner").name == "y"

def test_runlog_redacts_keys(tmp_path):
    log = RunLog(tmp_path / "events.jsonl"); log.log("x", "note", text="key gsk_abc123")
    assert "gsk_" not in (tmp_path / "events.jsonl").read_text()

def test_preflight_proxy_down():
    s = Settings(proxy_url="http://localhost:59999")
    t = time.monotonic()
    with pytest.raises(FactoryError, match="LiteLLM proxy not reachable"):
        preflight(s)
    assert time.monotonic() - t < 5
```

- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/test_llm.py tests/test_events.py -v` → FAIL.
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run to verify they pass** — same command → 5 passed.
- [ ] **Step 5: Live smoke test** — with the proxy running: `uv run python -c "from factory.config import load_settings; from factory.llm import ProxyLLM; from factory.events import RunLog; from pathlib import Path; print(ProxyLLM(load_settings(), RunLog(Path('smoke.jsonl'))).complete('cheap',[{'role':'user','content':'say ok'}],'smoke'))"`. Expected: a short reply. Then delete `smoke.jsonl`.
- [ ] **Step 6: Commit** — `"Add run log and LLM client with JSON retries and proxy preflight"`.

---

### Task 3: Workspace git helpers

**Files:**
- Create: `factory/workspace.py`, `tests/conftest.py` (fixture `mini_repo`), `tests/test_workspace.py`

**Interfaces:**
- Produces:
  - `@dataclass RunPaths: run_dir: Path, repo: Path, events: Path, status: Path, report: Path, plan: Path, context: Path`.
  - `create_run(src_repo: Path, runs_root: Path, run_id: str) -> RunPaths`. Local `git clone`, `git remote remove origin`, `core.autocrlf=false`, and a local `user.name`/`user.email` set to `factory`.
  - `head(repo: Path) -> str`.
  - `commit_all(repo: Path, message: str) -> str`, using `--no-verify --allow-empty` and returning the new sha.
  - `reset_hard(repo: Path, sha: str) -> None`, which also runs `git clean -fd`.
  - `changed_files(repo: Path, base: str) -> list[str]`: tracked changes against `base` plus untracked files, as posix paths.
  - `diff_text(repo: Path, base: str) -> str`: includes untracked files via `git add -N`.
  - `snapshot(repo: Path) -> tuple[str, str]`: `(head, git status --porcelain)`.
  - `new_run_id(request_path: Path) -> str`: `YYYYMMDD-HHMMSS-<stem>`.
- `mini_repo` fixture: a git repo in `tmp_path / "my repo"` (the path contains a space) with:
  - `calc.py`, containing `def add(a, b): return a + b`;
  - `tests/test_calc.py`, with 2 passing tests;
  - `pytest.ini`;
  - one commit.

- [ ] **Step 1: Write failing tests**
  - `test_create_run_in_path_with_spaces`: `create_run(mini_repo, tmp_path / "factory runs", "r1")` → repo exists, `git remote` prints nothing, `head` equals the source head.
  - `test_commit_and_reset`: edit `calc.py` → `commit_all` returns a new sha; edit again and add an untracked file → `reset_hard(sha)` restores the content and removes the untracked file.
  - `test_changed_files_includes_untracked`: modify `calc.py` and add `new.py` → `["calc.py", "new.py"]` (sorted).
  - `test_snapshot_detects_change`: `snapshot` before and after an edit to the source repo differ.
- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/test_workspace.py -v` → FAIL.
- [ ] **Step 3: Implement** with `subprocess.run([...], cwd=repo, check=True, capture_output=True, text=True)`.
- [ ] **Step 4: Run to verify they pass** → 4 passed.
- [ ] **Step 5: Commit** — `"Add workspace git helpers"`.

---

### Task 4: Verifier

**Files:**
- Create: `factory/verifier.py`, `tests/test_verifier.py`

**Interfaces:**
- Consumes: `changed_files`, `diff_text` (Task 3).
- Produces:
  - `@dataclass TestResult: passed: set[str], failed: set[str], crashed: bool, output: str` with property `all_green -> bool` (`not crashed and not failed`).
  - `run_tests(repo: Path, test_cmd: list[str], junit_path: Path, timeout_s: int = 900) -> TestResult`:
    - Appends `--junitxml=<junit_path>` to the command.
    - Test ids come from junit `classname` + `name`. failure, error and skip-with-error count as failed.
    - Sets `crashed=True` if the junit file is missing or empty, or if pytest's exit code is not in {0, 1}.
    - Keeps the last 8000 characters of output.
    - Strips `GROQ_API_KEY` from the env.
  - `run_lint(repo: Path, lint_cmd: list[str]) -> tuple[bool, str]` → `(True, "")` when `lint_cmd` is empty.
  - `protected_violations(repo: Path, base: str) -> list[str]`: the list of violations. A file in `changed_files(repo, base)` is a violation if its basename matches `test_*.py`, `*_test.py`, `conftest.py`, `pytest.ini`, `tox.ini` or `setup.cfg`, if it is `pyproject.toml` with a changed `[tool.pytest` section, or if it sits under a `tests/` directory. A violation is also reported for any added diff line matching `pytest.mark.skip`, `pytest.mark.xfail`, `pytest.skip(` or `@unittest.skip`.
  - `summarize_failures(result: TestResult, max_chars: int = 4000) -> str`: the failed test ids, then the tail of the output, truncated to `max_chars`.

- [ ] **Step 1: Write failing tests** (on `mini_repo`):
  - `test_run_tests_green`: 2 passed, `all_green`.
  - `test_run_tests_failure`: break `add` → `failed == {"tests.test_calc::test_add"}` (or the junit-derived equivalent; assert on substring `test_add`).
  - `test_run_tests_import_error_is_red`: write a syntax error into `calc.py` → `crashed or failed`, and `not all_green`.
  - `test_protected_edit_existing_test`: modify `tests/test_calc.py` → violation listed.
  - `test_protected_new_test_file_anywhere`: add `pkg/test_x.py` → violation; add `pytest.ini` change → violation.
  - `test_protected_skip_marker`: add `@pytest.mark.skip` in `calc.py` → violation.
  - `test_protected_clean_change`: change only `calc.py` body → `[]`.
- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/test_verifier.py -v` → FAIL.
- [ ] **Step 3: Implement** using `xml.etree.ElementTree` for junit parsing.
- [ ] **Step 4: Run to verify they pass** → 7 passed.
- [ ] **Step 5: Check on TinyDB** — `uv run python -c "from factory.verifier import run_tests; ..."` against `workspace/tinydb`: `all_green` True and the passed count matches Task 1 Step 7.
- [ ] **Step 6: Commit** — `"Add verifier: junit test results, protected files, failure summary"`.

---

### Task 5: Schemas, Codebase Analyst and Planner

**Files:**
- Create: `factory/schemas.py`, `factory/agents/__init__.py`, `factory/agents/analyst.py`, `factory/agents/planner.py`, `prompts/analyst.md`, `prompts/planner.md`, `factory/prompts.py`, `tests/test_schemas.py`, `tests/test_analyst.py`, `tests/test_planner.py`

**Interfaces:**
- Consumes: `LLMClient` (Task 2).
- Produces:
  - `schemas.py`:
    - `Task(id: str, description: str, files: list[str])`.
    - `Plan(summary: str, acceptance_criteria: list[str] (min 1), tasks: list[Task] (min 1, max 6), test_plan: list[str], assumptions: list[str])`. A validator rejects any file path that is absolute or contains `..`, and normalises `\` to `/`.
    - `ReviewResult(approved: bool, required_changes: list[str])`.
    - `TestFile(path: str, content: str)`.
    - `TestFiles(files: list[TestFile] (min 1))`.
  - `prompts.load(name: str, **vars) -> str`: reads `prompts/<name>.md` and fills `{var}` placeholders with `str.format_map`.
  - `analyst.build_context(repo: Path, llm: LLMClient, cache_dir: Path) -> str`:
    - Deterministic part: the `git ls-files` tree, then an `ast` index of public classes and functions with signatures for every `.py` file outside the tests, capped at 300 lines.
    - Then one `cheap` call summarising conventions and the test command, appended to the result.
    - Cached as `cache_dir/<head-sha>.md`, so a cache hit makes no LLM call.
  - `planner.make_plan(request: str, context: str, llm: LLMClient, retries: int) -> Plan`: uses alias `planner`, agent `planner`.

- [ ] **Step 1: Write failing tests**
  - `test_plan_rejects_escaping_paths`: `Plan` with a task file `../x.py` raises `ValidationError`; same for `C:/x.py` and `/etc/x`.
  - `test_plan_requires_tasks`: `tasks=[]` raises.
  - `test_plan_normalises_backslashes`: `tinydb\\table.py` becomes `tinydb/table.py`.
  - `test_build_context_indexes_symbols(mini_repo)`: the output contains `def add(a, b)` and the FakeLLM summary text; the second call makes no new LLM call (cache).
  - `test_make_plan_uses_planner_alias`: FakeLLM returns valid plan JSON → `Plan`, and `llm.calls[0] == ("planner", "planner")`.
- [ ] **Step 2: Run to verify they fail** → FAIL.
- [ ] **Step 3: Implement.** The planner prompt must ask for small tasks, each limited to 1–2 source files; no test files in `tasks[].files`; assumptions instead of questions; and JSON matching the `Plan` schema (insert `Plan.model_json_schema()`).
- [ ] **Step 4: Run to verify they pass** → 5 passed.
- [ ] **Step 5: Commit** — `"Add schemas, codebase analyst and planner"`.

---

### Task 6: Test Writer, Standards Reviewer and checklist

**Files:**
- Create: `factory/agents/test_writer.py`, `factory/agents/reviewer.py`, `prompts/test_writer.md`, `prompts/reviewer.md`, `checklists/standards.md`, `tests/test_test_writer.py`, `tests/test_reviewer.py`

**Interfaces:**
- Consumes: `Plan`, `TestFiles`, `ReviewResult` (Task 5); `LLMClient` (Task 2).
- Produces:
  - `test_writer.write_tests(plan: Plan, context: str, repo: Path, llm: LLMClient, feedback: str | None, retries: int) -> list[Path]`. Alias `planner`, agent `test_writer`. Each file is accepted only if its path is under `tests/`, its basename matches `test_factory_*.py`, and it does not already exist. Otherwise the whole reply is rejected and `complete_json` retries with that error. Writes the files and returns their absolute paths.
  - `test_writer.remove_tests(paths: list[Path]) -> None`.
  - `reviewer.review(diff: str, checklist: str, plan: Plan, llm: LLMClient, retries: int) -> ReviewResult`. Alias `reviewer`, agent `reviewer`; the diff is truncated to 30 000 characters.
  - `checklists/standards.md`: placeholder rules from the spec (type hints, docstrings on public functions, no stray prints, tests for new behaviour, follow existing style).

- [ ] **Step 1: Write failing tests**
  - `test_write_tests_creates_files(mini_repo)`: FakeLLM returns one file at `tests/test_factory_feature.py` → the file exists with that content.
  - `test_write_tests_rejects_existing_or_outside`: the first reply targets `tests/test_calc.py` (existing) and the second targets `calc_test.py` (outside `tests/`). The third is valid → only the valid file is written, and `len(llm.calls) == 3`.
  - `test_review_parses`: FakeLLM returns `{"approved": false, "required_changes": ["add docstring"]}` → parsed; `llm.calls[0][0] == "reviewer"`.
- [ ] **Step 2: Run to verify they fail** → FAIL.
- [ ] **Step 3: Implement.** Path validation goes inside a pydantic validator on a subclass, so `complete_json` retries automatically.
- [ ] **Step 4: Run to verify they pass** → 3 passed.
- [ ] **Step 5: Commit** — `"Add test writer, standards reviewer and checklist"`.

---

### Task 7: Coder adapter and OpenHands coder (time-boxed: about 2 hours)

**Files:**
- Create: `factory/coders/__init__.py`, `factory/coders/base.py`, `factory/coders/openhands_coder.py`, `factory/coders/openhands_worker.py`, `prompts/coder.md`, `tests/test_coders.py`

**Interfaces:**
- Consumes: `Settings`, `Task`, `Plan`, `RunLog`.
- Produces:
  - `@dataclass CoderResult: ok: bool, timed_out: bool, log_tail: str`.
  - `class CoderAdapter(ABC): run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult`.
  - `coder_prompt(task: Task, plan: Plan, feedback: str | None) -> str`. Fills `prompts/coder.md` with the task, the summary, the acceptance criteria, the files and the feedback. The prompt states that test files, `conftest.py` and pytest config must not be changed.
  - `child_env(settings: Settings, extra: dict[str, str]) -> dict[str, str]`: a copy of `os.environ` with `GROQ_API_KEY` and any `*_API_KEY` removed, then `extra` added.
  - `get_coder(settings: Settings, log: RunLog) -> CoderAdapter`: chooses by `settings.coder`.
  - `OpenHandsCoder`: writes the prompt to a temp file, then runs `[sys.executable, "-m", "factory.coders.openhands_worker", "--repo", repo, "--prompt-file", f]` with `timeout=settings.coder_timeout_s` and env `child_env(..., {"LLM_MODEL": "litellm_proxy/coder", "LLM_BASE_URL": proxy_url, "LLM_API_KEY": proxy_key})`. Logs `kind="coder"`.
  - `openhands_worker.py`: an `Agent` with `TerminalTool` and `FileEditorTool`, `Conversation(agent=agent, workspace=str(repo))`, `send_message(prompt)`, `run()`. It exits 0 on finish and 1 on an exception, with the traceback on stderr.

- [ ] **Step 1: Write failing tests**
  - `test_child_env_strips_keys(monkeypatch)`: with `GROQ_API_KEY` and `OPENAI_API_KEY` set → neither is in `child_env(...)`, and the `extra` keys are present.
  - `test_get_coder_selects`: `coder="openhands"` → `OpenHandsCoder`, `coder="aider"` → `AiderCoder` (that class is a stub raising `NotImplementedError` until Task 8).
  - `test_coder_prompt_has_rules`: the prompt contains the task description, every acceptance criterion and the words "Do not modify test files".
- [ ] **Step 2: Run to verify they fail** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify they pass** → 3 passed.
- [ ] **Step 5: Live check on Windows.** With the proxy running, make a throwaway copy with `create_run(workspace/tinydb, runs_root, "oh-smoke")`. Run `OpenHandsCoder` with the task "Add a method `Table.pluck(field)` to tinydb/table.py returning a list of the field's values across all documents, skipping documents without it". Expected: `ok=True` and `table.py` changed.
- [ ] **Step 6: Time-box decision.**
  - If Step 5 has not succeeded after about 2 hours of effort on this task, set `coder = "aider"` in `factory.toml`.
  - Record the failure (error, terminal backend, what was tried) in `NOTES-for-saturday.md` under "OpenHands on Windows".
  - Keep the OpenHands code as it is.
- [ ] **Step 7: Commit** — `"Add coder adapter and OpenHands coder"`.

---

### Task 8: Aider coder

**Files:**
- Modify: `factory/coders/__init__.py`
- Create: `factory/coders/aider_coder.py`; Modify: `tests/test_coders.py`

**Interfaces:**
- Consumes: `CoderAdapter`, `coder_prompt`, `child_env` (Task 7).
- Produces: `AiderCoder(CoderAdapter)`, which runs:
  `["aider", "--model", "openai/coder", "--openai-api-base", proxy_url + "/v1", "--openai-api-key", proxy_key, "--yes-always", "--no-auto-commits", "--no-check-update", "--no-show-model-warnings", "--edit-format", "diff", "--message-file", f, *task.files]`
  with `cwd=repo`, `child_env`, and `timeout=settings.coder_timeout_s`.

- [ ] **Step 1: Write failing test** — `test_aider_command(monkeypatch)`: monkeypatch `subprocess.run` to capture its arguments. Assert that `--no-auto-commits` and `--message-file` are present, that `task.files` come last, and that `GROQ_API_KEY` is not in the env.
- [ ] **Step 2: Run to verify it fails** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify it passes** → PASS.
- [ ] **Step 5: Live check** — the same `Table.pluck` task as Task 7 Step 5, in a fresh copy (`"aider-smoke"`) → `table.py` changed and `ok=True`.
- [ ] **Step 6: Commit** — `"Add Aider coder"`.

---

### Task 9: Orchestrator

**Files:**
- Create: `factory/orchestrator.py`, `tests/test_orchestrator.py`; Modify: `tests/fakes.py` (add `FakeCoder`)

**Interfaces:**
- Consumes: everything from Tasks 2–8.
- Produces:
  - `@dataclass RunOutcome: run_id: str, verdict: Literal["full_green","partial","baseline_red","no_progress","error"], final_sha: str, loops: int, new_tests_passed: int, new_tests_total: int, reviewer_approved: bool | None, paths: RunPaths`.
  - `run_pipeline(request_path: Path, settings: Settings, llm: LLMClient | None = None, coder: CoderAdapter | None = None, run_id: str | None = None) -> RunOutcome`. When `llm` or `coder` is `None` it builds the real ones and calls `preflight`.
  - `FakeCoder(CoderAdapter)`: `__init__(self, edits: list[Callable[[Path], None]])`; each `run` call pops and applies one edit.
- Algorithm: the spec's "What green means" section, exactly:

```
snapshot target_repo -> pristine_before
paths = create_run(...); log "run_start"
context = build_context; baseline = run_tests
if not baseline.all_green: verdict baseline_red, stop
base_sha = head
plan = make_plan -> write plan.json
feedback = None
for attempt in range(1 + test_writer_repairs):
    files = write_tests(plan, ..., feedback); r = run_tests
    new_ids = ids from files; collected = new_ids present in r.passed|r.failed and not r.crashed
    if collected: break
    remove_tests(files); feedback = summarize_failures(r)
else: log "no_valid_tests"; files = []
if new tests all pass already: log warning "new_tests_already_pass"
tests_sha = commit_all("factory: tests")
checkpoint = (tests_sha, count of new_ids passing)
feedback = None
for loop in 1..fix_loop_cap:
    for task in plan.tasks: coder.run(task, plan, repo, feedback)
    v = protected_violations(repo, tests_sha)
    if v: reset_hard(checkpoint.sha); feedback = "Protected files changed: ..."; continue
    r = run_tests; lint_ok = run_lint
    old_ok = baseline.passed <= r.passed
    if old_ok and lint_ok and new_passed(r) >= checkpoint.new_passed:
        checkpoint = (commit_all(f"factory: green after loop {loop}"), new_passed(r))
        if r.all_green:
            review = review(diff_text(repo, base_sha), ...)
            if review.approved: verdict full_green; break
            feedback = "Reviewer requires: ..."; continue
        feedback = summarize_failures(r)
    else:
        feedback = summarize_failures(r); reset_hard(checkpoint.sha)
final: reset_hard(checkpoint.sha); verdict partial if checkpoint advanced past tests_sha else no_progress (unless full_green)
compare snapshot(target_repo) with pristine_before -> mismatch: log "pristine_changed", verdict error
log "run_end" with the RunOutcome fields
```

- [ ] **Step 1: Write failing tests** (on `mini_repo` with `FakeLLM` and `FakeCoder`; the plan has one task; the Test Writer adds a test asserting `calc.mul(2, 3) == 6`):
  - `test_full_green_first_loop`: the coder adds `mul`; the reviewer approves → `verdict == "full_green"`, `loops == 1`, and the final commit message is `"factory: green after loop 1"`.
  - `test_regression_reverts_to_checkpoint`: loop 1 breaks `add`, loop 2 adds `mul` → `full_green`, `loops == 2`, and loop 1's change is not in the history.
  - `test_protected_violation_reverted`: loop 1 edits `tests/test_calc.py`, loop 2 adds `mul` → `full_green`, and `tests/test_calc.py` equals its baseline content.
  - `test_cap_reached_keeps_last_checkpoint`: the coder never adds `mul` (5 no-op edits) → `verdict == "no_progress"`, `loops == 5`, and HEAD equals `tests_sha`.
  - `test_reviewer_rejection_loops`: the reviewer rejects once, then approves → `full_green`, `loops == 2`, and the second coder call received feedback containing "Reviewer requires".
  - `test_baseline_red_stops`: `mini_repo` with a failing test → `baseline_red` and zero coder calls.
  - `test_test_writer_repair`: the first test file has a syntax error and the second is valid → the run continues, and the first file is absent from the "tests" commit.
- [ ] **Step 2: Run to verify they fail** — `uv run pytest tests/test_orchestrator.py -v` → FAIL.
- [ ] **Step 3: Implement** `run_pipeline` following the algorithm above.
- [ ] **Step 4: Run to verify they pass** → 7 passed, and `uv run pytest` is fully green.
- [ ] **Step 5: Commit** — `"Add orchestrator with fix loop, checkpoints and revert-to-green"`.

---

### Task 10: Reporter, status page and `run`/`ui` commands

**Files:**
- Create: `factory/reporter.py`, `ui/index.html`, `tests/test_reporter.py`; Modify: `factory/cli.py`, `factory/orchestrator.py`

**Interfaces:**
- Consumes: `RunLog.read`, `RunPaths`, `RunOutcome`.
- Produces:
  - `build_status(events: list[dict], now: datetime) -> dict` with keys `run_id`, `stage` (agent of the last event), `loop`, `elapsed_s`, `tokens` (summed), `llm_calls`, `rate_limited` (count of events with `error` containing `429`), `last_event`, `verdict` (from `run_end` or `None`).
  - `write_report(paths: RunPaths, outcome: RunOutcome, events: list[dict]) -> None`: writes `report.md` with the verdict, loops, new tests passed/total, reviewer verdict, tokens, wall time, plan assumptions and failing tests.
  - `python -m factory.reporter <run_dir> --interval 60` loops: it reads `events.jsonl` and writes `status.json` into the run dir and `runs_root/latest-status.json`. It exits after writing once more when it sees `run_end`.
  - `run_pipeline` starts the reporter subprocess after `create_run`, terminates it in `finally`, and calls `write_report`.
  - CLI:
    - `factory run --request <path> [--coder openhands|aider]` prints the verdict and report path.
    - `factory ui [--port 8765]` serves `ui/index.html` and `/status.json` (from `latest-status.json`) with `http.server`.
  - `ui/index.html`: plain HTML and JavaScript; fetches `/status.json` every 5 s and shows the stage, loop, elapsed time, tokens, rate limits and verdict.

- [ ] **Step 1: Write failing tests**
  - `test_build_status_sums_tokens`: three `llm_call` events with 10/20/30 total tokens → `tokens == 60`, and `llm_calls == 3`.
  - `test_build_status_counts_rate_limits`: one event with `error="429 Too Many Requests"` → `rate_limited == 1`.
  - `test_build_status_verdict_from_run_end`.
  - `test_write_report_contains_verdict(tmp_path)`.
- [ ] **Step 2: Run to verify they fail** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify they pass** → 4 passed, and the full suite is green.
- [ ] **Step 5: First real end-to-end run.**
  - Write `evals/requests/01-pluck.md` (the `Table.pluck` request from Task 7).
  - Start the proxy and the UI, then run `uv run factory run --request evals/requests/01-pluck.md`.
  - Expected: a verdict of `full_green` or `partial`, `report.md` written, and the status page updating at least once.
  - Record any failure in `NOTES-for-saturday.md`.
- [ ] **Step 6: Commit** — `"Add reporter, status page, run and ui commands"`.

---

### Task 11: Evals

**Files:**
- Create: `evals/requests/02-between-query.md`, `evals/requests/03-search-limit.md`, `evals/requests/04-read-only.md`, `evals/hidden_tests/<request-stem>/test_hidden_*.py` (one folder per request, including `01-pluck`), `factory/evals.py`, `tests/test_evals.py`; Modify: `factory/cli.py`

**Interfaces:**
- Consumes: `run_pipeline`, `run_tests`, `RunOutcome`.
- Produces:
  - `@dataclass EvalRow: request: str, verdict: str, hidden_passed: int, hidden_total: int, suite_green: bool, loops: int, tokens: int, wall_s: float, infra: bool`.
  - `score_run(outcome: RunOutcome, hidden_dir: Path, settings: Settings) -> EvalRow`: copies the hidden tests into `repo/tests/hidden/` after the run, runs the full suite, and sets `infra=True` if the run errored and the events show 429s.
  - `run_evals(settings: Settings, only: list[str] | None = None) -> list[EvalRow]`: writes `runs_root/evals-<timestamp>.md` with a markdown table of the rows.
  - CLI: `factory eval [--only 01-pluck ...]`.
- The requests, in rising difficulty:
  - **01:** `Table.pluck(field)`.
  - **02:** `Query().field.between(low, high)`, inclusive, combinable with `&` and `|`.
  - **03:** `limit` and `skip` keyword arguments on `Table.search`. They must not corrupt the query cache: a search with no limit after a limited search returns all results.
  - **04:** `TinyDB(path, read_only=True)` and a `ReadOnlyMiddleware`. Writes raise `PermissionError`, and reads work. This touches `database.py`, `middlewares.py` and `table.py`.
- Each hidden test file has 4–8 tests covering the request's acceptance points, including one edge case each (missing field, empty table, `low > high`, a `skip` beyond the end).

- [ ] **Step 1: Write failing test** — `test_score_run_counts_hidden(mini_repo)`: given an outcome whose repo already contains `mul` and a hidden test dir with 2 tests (1 passing, 1 failing) → `hidden_passed == 1`, `hidden_total == 2`.
- [ ] **Step 2: Run to verify it fails** → FAIL.
- [ ] **Step 3: Implement** `factory/evals.py` and the CLI subcommand.
- [ ] **Step 4: Run to verify it passes** → PASS.
- [ ] **Step 5: Validate the hidden tests.** For each request, copy its hidden tests into a fresh copy of pristine TinyDB and run them. Expected: every hidden test fails (or errors) at baseline. A hidden test that passes on pristine TinyDB is rewritten.
- [ ] **Step 6: Run the evals** — `uv run factory eval` with the proxy running. Expected: an `evals-*.md` table with 4 rows.
- [ ] **Step 7: Commit** — `"Add eval requests, hidden tests and eval runner"`.

---

### Task 12: Notes for Saturday

**Files:**
- Create or modify: `NOTES-for-saturday.md`, `README.md`

- [ ] **Step 1: Write `NOTES-for-saturday.md`** from the eval table and the run logs. Include:
  - the eval table;
  - where each open model failed (malformed JSON rate, bad edits, rate limits, loops used);
  - the outcome of OpenHands on Windows and the Coder recommendation for Saturday;
  - which prompts or schemas changed during the trial and why;
  - the top 5 things to do differently on site.
- [ ] **Step 2: Update `README.md`** with the setup, proxy, run, eval and ui commands, and a note to rotate the Groq key.
- [ ] **Step 3: Commit** — `"Add trial notes for Saturday and README"`.
