# Buildathon Factory v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the trial factory into the Saturday factory: any language (stack profiles), a problem statement split into features run one after another, hold-out tests, secrets scan, reviewer cap, slide-20 status report, and a Coditas-branded control screen.

**Architecture:** The trial's per-request pipeline (`_execute`) becomes `run_feature`, driven by a new run-level loop (`run_problem`) that does intake, stack resolution, analysis, the Manager split and questions once, then each feature in order on one run repo. Everything Python-specific moves into a `StackProfile`. The control screen is the existing stdlib HTTP server plus a JSON API and a job manager that starts runs as subprocesses.

**Tech Stack:** Python 3.12, uv, pydantic 2, stdlib `http.server`, git CLI, LiteLLM proxy (unchanged), Aider/OpenHands coders (unchanged), pytest; Node 24 + Jest + ts-jest for the TypeScript practice repo.

**Spec:** `docs/superpowers/specs/2026-12-10-buildathon-factory-v2-design.md` (read it first; section numbers below refer to it).

## Global Constraints

- Run time uses free models through the existing proxy only; no new model aliases (`planner`, `reviewer`, `cheap`, `coder`).
- The Verifier (JUnit XML) is the only judge of green; no LLM decides pass/fail.
- Every non-Verifier part (reporter, reviewer, push, delivery, gitleaks, status export) is best-effort: log the failure, never change a verdict, never mask the real error.
- Must work on Windows 11 (dev) and macOS (Saturday). Every subprocess gets an argv list (never `shell=True`) with argv[0] resolved by `shutil.which` (Windows `.cmd` shims such as `npm`, `npx`).
- No new runtime dependencies in `pyproject.toml`.
- Child processes never inherit `*_API_KEY` variables (existing `child_env` / `_child_env`).
- Logs never contain secret values: secrets-scan events carry file and line only.
- All files written with `encoding="utf-8", newline="\n"`; JSON state files written atomically (reuse `reporter._write_atomic`, move it to `factory/fsutil.py` as `write_atomic(path, text)`).
- Commits made by the factory: author `factory`, message prefix `factory:`, `--no-verify`. Commits made by implementers: `git commit --no-verify`, no attribution trailers.
- Defaults (spec): `run_budget_s=10800`, `feature_budget_s=2400`, `question_timeout_s=300`, `status_interval_s=180`, `reviewer_max_rejections=1`, `max_features=8`, `push=false`, Manager questions at most 5.
- The existing tests may be changed only where the spec changes behaviour (spec section 6); list each such change in the commit message.
- Full suite must pass: `uv run pytest -q` (from repo root).

## Review Focus

1. **Windows command shims.** A profile whose `test_cmd` starts with `npx`/`npm` must run on Windows, where those are `.cmd` files. Expect the command to resolve and run, not `FileNotFoundError`. Test in Task 2: `test_run_tests_resolves_argv0_with_which`.
2. **A repo with zero tests.** A runner's "no tests found" exit code is a valid empty baseline, not a crash, and the run proceeds. Test in Task 2 (`test_empty_exit_code_is_empty_not_crash`) and Task 9 (`test_zero_test_repo_proceeds`).
3. **Build output and `node_modules` showing up as changes.** These must never count as protected violations, never be committed and never appear in diffs. Test in Task 8: `test_install_excludes_artifacts_from_git`.
4. **Stop or crash in the middle of a feature, then resume.** The repo is at the last checkpoint and the interrupted feature counts as not done. Resume continues it and does not redo `done` features. Test in Task 11: `test_resume_skips_done_and_retries_running`.
5. **A stale `active.json` after the run process died.** The screen must not refuse new runs forever. Test in Task 13: `test_dead_pid_is_not_active`.

---

## File map

| File | Responsibility | Task |
|---|---|---|
| `factory/config.py` | new settings fields | 1 |
| `factory/stacks.py` | `StackProfile`, built-in profiles, detection, path rules, command rendering | 1 |
| `factory/fsutil.py` | `write_atomic` | 1 |
| `factory/verifier.py` | profile-driven test runs, protection, right-reason, compile-crash rule | 2 |
| `factory/secrets.py` | secrets scan of a diff, optional gitleaks | 3 |
| `factory/agents/manager.py`, `prompts/manager.md`, `factory/schemas.py` | Manager agent and its schemas | 4 |
| `factory/questions.py` | questions.json / answers.json, wait with timeout | 5 |
| `factory/intake.py` | repo URL or path → pristine clone; delivery branch; push | 6 |
| `factory/agents/analyst.py` | multi-language symbol index, rules collection, example test | 7 |
| `factory/agents/test_writer.py`, `prompts/test_writer*.md` | profile-aware test paths, hold-out files | 7 |
| `factory/stack_setup.py`, `prompts/stack_profile.md` | resolve profile: override → detect → LLM → question; install; baseline | 8 |
| `factory/orchestrator.py` (`run_feature`) | per-feature pipeline: known-failing baseline, set-difference ids, compile crash, secrets, reviewer cap, rules to agents | 9 |
| `factory/orchestrator.py` (hold-out part) | hold-out tests out of repo, checked when visible tests are green | 10 |
| `factory/orchestrator.py` (`run_problem`, `resume_run`), `factory/state.py` | run-level loop, state.json, retry pass, delivery, push, budgets | 11 |
| `factory/reporter.py`, `templates/status.md` | slide-20 `status.md`, richer `status.json` | 12 |
| `factory/ui_server.py` | JSON API, static files, job manager | 13 |
| `ui/index.html`, `ui/app.js`, `ui/app.css` | Coditas-branded control screen | 14 |
| `factory/cli.py` | new `run` flags, `resume`, `ui --host`, `setup` for eval repos | 11 (run/resume), 13 (ui), 15 (setup) |
| `factory/evals.py`, `evals/**` | set-difference scoring, per-eval repo, TS practice repo, multi-feature problem | 15 |
| `README.md`, `docs/SATURDAY-BUILD-GUIDE.md`, `NOTES-for-saturday.md`, `rules/README.md` | docs | 16 |

## Execution waves (tasks in a wave are independent and can run in parallel)

- Wave 1: Tasks 1, 3, 4, 5, 6
- Wave 2: Tasks 2, 7, 12 (all need Task 1)
- Wave 3: Tasks 8, 13 (8 needs 2 and 5; 13 needs only the interfaces fixed below)
- Wave 4: Task 9, then 10, then 11 (sequential, same file)
- Wave 5: Tasks 14, 15 (14 needs 13; 15 needs 11)
- Wave 6: Task 16, then Task 17 (end-to-end, run by the controller)

---

### Task 1: Settings, stack profiles, atomic writes

**Files:**
- Modify: `factory/config.py`, `factory.toml`, `factory/reporter.py` (import `write_atomic`)
- Create: `factory/stacks.py`, `factory/fsutil.py`
- Test: `tests/test_stacks.py`, `tests/test_config.py`

**Interfaces:**
- Produces (`factory/config.py`, new or changed `Settings` fields):
  `stack: str = "auto"`; `test_cmd: list[str] = []` (empty = use the profile's); `run_budget_s: int = 10800`; `feature_budget_s: int = 2400`; `question_timeout_s: int = 300`; `ask_questions: bool = True`; `status_interval_s: int = 180`; `status_export_path: Path | None = None`; `team_name: str = "ai-factory"`; `reviewer_max_rejections: int = 1`; `max_features: int = 8`; `retry_failed_features: bool = True`; `push: bool = False`; `workspace_root: Path = Path("workspace")`; `rules_dir: Path = Path("rules")`; `prices_per_mtok: dict[str, float] = {}` (alias → USD per 1M tokens); `install_timeout_s: int = 900`. Remove `reporter_interval_s` (replaced by `status_interval_s`) and the `{python}` validator (rendering moves to `stacks.render_cmd`). `workspace_root`, `rules_dir`, `status_export_path` join `_PATH_FIELDS`.
- Produces (`factory/stacks.py`):
  ```python
  class StackProfile(BaseModel):
      name: str
      detect: list[str]                 # root-level glob patterns, e.g. ["package.json"]
      install_cmds: list[list[str]] = []
      test_cmd: list[str]               # tokens may contain {python} {junit} {junit_dir}
      test_env: dict[str, str] = {}     # values may contain the same placeholders
      junit_glob: str | None = None     # repo-relative glob when the runner picks its own report paths
      ok_exit_codes: list[int] = [0, 1]
      empty_exit_codes: list[int] = []
      test_globs: list[str]             # fnmatch on repo-relative posix paths
      test_dirs: list[str]              # any file under these dir names is a test file
      protected_files: list[str] = []   # fnmatch on basenames (runner config)
      skip_pattern: str                 # regex on added lines
      right_reason: list[str]           # regexes on a failure's "<Type>: <message>" detail
      compile_error: list[str] = []     # regexes on crash output lines
      test_decl: str                    # regex counting test cases in a source file
      source_exts: list[str]
      symbol_patterns: list[str] = []   # regexes for the non-Python symbol index (group 1 = symbol line)
      excludes: list[str] = []          # build artefacts for .git/info/exclude
      test_writer_hints: str = ""
      lint_cmd: list[str] = []
  BUILTIN: dict[str, StackProfile]   # keys: python-pytest, node-jest, node-vitest, java-maven, java-gradle, go, dotnet, rust-cargo, ruby-rspec
  DETECT_ORDER: list[str]            # node-vitest, node-jest, java-maven, java-gradle, go, dotnet, rust-cargo, ruby-rspec, python-pytest
  def get_profile(name: str) -> StackProfile            # unknown name -> FactoryError listing names
  def detect_profiles(repo: Path) -> list[StackProfile] # all matches, DETECT_ORDER order
  def install_commands(profile: StackProfile, repo: Path) -> list[list[str]]
  def render_cmd(tokens: list[str], junit: Path, junit_dir: Path, python: str) -> list[str]
  def render_env(env: dict[str, str], junit: Path, junit_dir: Path, python: str) -> dict[str, str]
  def with_test_cmd(profile: StackProfile, cmd: list[str]) -> StackProfile
  def is_test_path(profile: StackProfile, path: str) -> bool
  def is_protected_path(profile: StackProfile, path: str) -> bool   # test path or protected basename
  def is_artifact(profile: StackProfile, path: str) -> bool         # matches excludes or __pycache__/*.pyc/*.pyo
  def count_test_decls(profile: StackProfile, text: str) -> int
  ```
- Produces (`factory/fsutil.py`): `write_atomic(path: Path, text: str) -> None` (moved from `reporter._write_atomic`, same behaviour).

Profile values: take commands, report paths, exit codes and patterns from `docs/SATURDAY-BUILD-GUIDE.md` section 3.12 tables A and B, plus spec 5.2 and 5.2.5. Pinned values:
- `python-pytest`: test_cmd `["{python}","-m","pytest","-q","-p","no:cacheprovider","--junitxml={junit}"]`, ok `[0,1]`, empty `[5]`, the trial's protected basenames, dirs `tests,test,testing`, skip pattern = trial `_SKIP_PATTERN`, right_reason = trial `_RIGHT_REASON_TYPES` and signature hints as regexes, `test_decl` `^\s*(async\s+)?def test_\w+\(`, hints = the trial prompt's lazy-import rule.
- `node-jest`: install = `npm ci` if `package-lock.json` exists else `npm install`, then `npm install --no-save jest-junit`; test_cmd `["npx","jest","--ci","--passWithNoTests","--reporters=default","--reporters=jest-junit"]`; test_env `{"JEST_JUNIT_OUTPUT_FILE": "{junit}", "JEST_JUNIT_REPORT_TEST_SUITE_ERRORS": "true"}`; excludes `node_modules/`, `coverage/`, `dist/`; compile_error includes `error TS2305|TS2307|TS2339|TS2304|TS2551|TS2724`.
- `node-vitest`: test_cmd `["npx","vitest","run","--passWithNoTests","--reporter=junit","--outputFile={junit}"]`.
- Node detection: both node profiles detect on `package.json`; `detect_profiles` keeps `node-vitest` only if `vitest` is in dependencies/devDependencies or `scripts.test`, `node-jest` only if `jest` is.
- `java-maven`: junit_glob `target/surefire-reports/TEST-*.xml`, compile_error `cannot find symbol|package \S+ does not exist`; `java-gradle`: test_cmd `["./gradlew","cleanTest","test"]` (`gradlew.bat` on Windows), junit_glob `build/test-results/test/*.xml`.

- [ ] **Step 1: Write failing tests in `tests/test_stacks.py`**: `test_detect_python` (pyproject only → `[python-pytest]`), `test_detect_jest_vs_vitest` (package.json devDependencies decide; both absent → no node profile), `test_detect_order_node_before_python` (package.json + pyproject → node first), `test_detect_none` (empty dir → `[]`), `test_get_profile_unknown_raises`, `test_render_cmd_substitutes_junit_with_spaces` (path containing a space stays one argv item), `test_render_env`, `test_install_commands_npm_ci_with_lockfile` / `_without_lockfile`, `test_is_test_path_per_profile` (`src/a.test.ts` true for jest, `tests/x.py` true for python, `calc.py` false), `test_is_protected_path_config` (`jest.config.js`, `conftest.py`), `test_is_artifact` (`node_modules/x/y.js`, `a/__pycache__/b.pyc` true; `src/a.ts` false), `test_count_test_decls` (python 2 defs → 2; jest `it(`+`test(` → 2; java `@Test` ×3 → 3), `test_with_test_cmd_overrides_only_cmd`.
- [ ] **Step 2: Add `test_config.py` cases**: new defaults (`run_budget_s == 10800`, `feature_budget_s == 2400`, `status_interval_s == 180`, `push is False`, `test_cmd == []`), and that `reporter_interval_s` in a toml now fails (`extra="forbid"`). Update the trial test `test_default_budget_is_forty_minutes` in `tests/test_orchestrator.py` to assert `feature_budget_s == 2400` (behaviour change: the 40 min is now per feature).
- [ ] **Step 3: Run** `uv run pytest tests/test_stacks.py tests/test_config.py -q`. Expect failures (module missing, fields missing).
- [ ] **Step 4: Implement** `factory/stacks.py`, `factory/fsutil.py`, the config fields, and update `factory.toml`: drop `test_cmd`, rename `reporter_interval_s` → `status_interval_s = 180`, set `run_budget_s = 10800`, add `feature_budget_s = 2400`, `team_name = "ai-factory"`, `stack = "auto"`.
- [ ] **Step 5: Run** `uv run pytest tests/test_stacks.py tests/test_config.py -q`. Expect PASS. Then run the full suite. Expect failures only where callers still pass the removed `settings.test_cmd` or `reporter_interval_s`. Fix those call sites minimally (`render_cmd` with the python profile) so the suite is green. Later tasks replace these call sites.
- [ ] **Step 6: Commit** `feat: stack profiles and v2 settings`.

### Task 2: Profile-driven Verifier

**Files:**
- Modify: `factory/verifier.py`
- Create: `tests/fixtures/junit/{jest.xml,vitest.xml,surefire/TEST-com.example.CalcTest.xml,gotestsum.xml,dotnet.xml,nextest.xml,rspec.xml}` (small realistic samples; one passing, one failing case each)
- Test: `tests/test_verifier.py`

**Interfaces:**
- Consumes: `StackProfile`, `render_cmd`, `render_env`, `is_protected_path`, `is_artifact` (Task 1).
- Produces:
  ```python
  @dataclass
  class TestResult:  # existing fields plus:
      empty: bool = False            # runner said "no tests"; not crashed, no ids
      @property
      def ids(self) -> set[str]: ... # passed | failed
      def green_except(self, known_failing: set[str]) -> bool: ...  # not crashed and failed <= known_failing
  def run_tests(repo: Path, profile: StackProfile, junit_path: Path, timeout_s: int, python: str = sys.executable) -> TestResult
  def parse_junit_files(paths: list[Path]) -> tuple[set[str], set[str], dict[str, str]]
  def protected_violations(repo: Path, base: str, profile: StackProfile) -> list[str]
  def added_skip_markers(repo: Path, base: str, profile: StackProfile) -> list[str]
  def failed_for_right_reason(detail: str, profile: StackProfile) -> bool
  def compile_crash_right_reason(output: str, new_files: list[str], profile: StackProfile) -> bool
  def missing_symbols(output: str, profile: StackProfile) -> list[str]   # names from compile errors, for hold-out feedback
  def is_build_artifact(path: str) -> bool                               # kept for callers without a profile
  ```
- Rules: argv[0] resolved with `shutil.which` (cwd = repo; fall back to the raw token). When `profile.junit_glob` is set, delete the matching files before the run, then parse all matches after it. Otherwise use `junit_path`. An exit code in `empty_exit_codes` gives `empty=True, crashed=False`. A junit `<testcase>` with no `classname` uses its `file` attribute, or failing that the testsuite `name`. The pyproject pytest-table check applies only when `profile.name == "python-pytest"`. `compile_crash_right_reason` is True only if the output has at least one line matching `profile.compile_error`, and every such line (or the 2 lines before it) names a basename from `new_files`.

- [ ] **Step 1: Write failing tests**: `test_parse_jest_junit`, `test_parse_vitest_junit`, `test_parse_surefire_dir_merges_files`, `test_parse_gotestsum`, `test_parse_dotnet`, `test_parse_nextest`, `test_parse_rspec` (each asserts exact passed/failed ids and one failure detail). Also `test_run_tests_uses_profile_cmd_and_env` (a fake profile whose test_cmd is `[sys.executable, script, "{junit}"]`, where the script writes the junit file named in an env var), `test_run_tests_resolves_argv0_with_which` (monkeypatch `shutil.which` to return a path, assert it is argv[0]), `test_empty_exit_code_is_empty_not_crash`, `test_unknown_exit_code_is_crash`, `test_junit_glob_stale_files_deleted`, `test_protected_violations_node_profile` (changing `src/a.test.ts` or `jest.config.js` is a violation, `node_modules/x.js` is not), `test_skip_markers_jest` (`it.skip(` and `xit(` added → reported), `test_right_reason_per_profile` (jest `TypeError: x is not a function` → True; jest `ReferenceError: setup is not defined` inside a beforeEach → leave to the regexes, but assert `SyntaxError` → False), `test_compile_crash_right_reason_only_new_files` (javac output naming `FactoryCartTest.java` → True; naming `Cart.java` → False), `test_missing_symbols_tsc_and_javac`.
- [ ] **Step 2: Update existing verifier tests** to pass `BUILTIN["python-pytest"]` where they called `run_tests(repo, test_cmd, ...)` / `protected_violations(repo, base)`. Behaviour must stay the same; a test may change only in how it calls the function.
- [ ] **Step 3: Run** `uv run pytest tests/test_verifier.py -q`. Expect the new tests to FAIL.
- [ ] **Step 4: Implement** the interfaces above in `factory/verifier.py`.
- [ ] **Step 5: Run** `uv run pytest tests/test_verifier.py -q`. Expect PASS. Then run the full suite: callers in the orchestrator, evals and cli pass `BUILTIN["python-pytest"]` (temporary) until Tasks 9 and 15.
- [ ] **Step 6: Commit** `feat: profile-driven verifier (any JUnit runner, compile-crash rule)`.

### Task 3: Secrets scan

**Files:**
- Create: `factory/secrets.py`
- Test: `tests/test_secrets.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class SecretHit:
      path: str
      line: int        # line number in the post-image file
      kind: str        # e.g. "private_key", "aws_access_key", "groq_key", "openrouter_key", "openai_key", "github_token", "slack_token", "assigned_secret"
  def scan_diff(diff: str) -> list[SecretHit]                  # added lines only
  def run_gitleaks(repo: Path, timeout_s: int = 120) -> list[SecretHit] | None   # None when gitleaks is not on PATH or fails
  def scan(repo: Path, base: str) -> list[SecretHit]           # scan_diff(diff_text(repo, base)) + gitleaks hits, de-duplicated
  def format_hits(hits: list[SecretHit]) -> str                # "path:line (kind)" lines, never the value
  ```
- `assigned_secret` matches `(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*["'][^"'\s]{12,}["']`, case-insensitive. Lines that read the value from env or config (`os.environ`, `process.env`, `getenv`, `${`) never match.

- [ ] **Step 1: Write failing tests**: `test_detects_each_kind` (one added line per kind → its kind), `test_ignores_removed_and_context_lines`, `test_ignores_env_reads` (`api_key = os.environ["X"]`, `const token = process.env.TOKEN`), `test_short_literal_not_flagged` (`password = "x"`), `test_line_numbers_from_hunk_headers`, `test_format_hits_never_contains_value`, `test_gitleaks_absent_returns_none` (monkeypatch `shutil.which` → None).
- [ ] **Step 2: Run** `uv run pytest tests/test_secrets.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** `factory/secrets.py`. For gitleaks, use `gitleaks detect --no-git --source <repo> --report-format json --report-path <tmp> --exit-code 0` and map its `File`/`StartLine`/`RuleID`. Any error → `None`.
- [ ] **Step 4: Run** `uv run pytest tests/test_secrets.py -q`. Expect PASS.
- [ ] **Step 5: Commit** `feat: secrets scan for factory commits`.

### Task 4: Manager agent

**Files:**
- Modify: `factory/schemas.py`
- Create: `factory/agents/manager.py`, `prompts/manager.md`
- Test: `tests/test_manager.py`

**Interfaces:**
- Produces (`factory/schemas.py`):
  ```python
  class Feature(BaseModel):
      id: str                          # "f1", "f2", ... (validated: ^f\d+$)
      title: str                       # <= 60 chars, used in the status line
      description: str
      acceptance_criteria: list[str] = Field(min_length=1)
      contract: list[str] = []         # names/signatures/routes/paths copied verbatim from the problem
      depends_on: list[str] = []
  class Question(BaseModel):
      id: str                          # "q1", ...
      question: str
      default_assumption: str
      blocking: bool = False
  class ManagerPlan(BaseModel):
      summary: str
      features: list[Feature] = Field(min_length=1, max_length=8)
      questions: list[Question] = Field(default_factory=list, max_length=5)
      assumptions: list[str] = []
      # validators: unique feature ids; unique question ids; depends_on only names EARLIER features
  ```
- Produces (`factory/agents/manager.py`):
  ```python
  MAX_PROBLEM_CHARS = 30_000
  def make_features(problem: str, context: str, rules: str, llm: LLMClient, retries: int, max_features: int) -> ManagerPlan
  def feature_request(feature: Feature, plan: ManagerPlan, answers: dict[str, str]) -> str
  ```
- `make_features` uses alias `planner`, agent `"manager"`, and truncates the problem past `MAX_PROBLEM_CHARS` with a marker. If `len(features) > max_features`, the reply is rejected through the JSON retry, with that reason in the validation error. `feature_request` returns markdown with these sections, in order: `# Feature <id>: <title>`, the description, `## Acceptance criteria`, `## Fixed contract (use these names exactly)` (only when the contract is non-empty), `## Overall problem` (the summary), `## Assumptions` (plan assumptions plus answered questions as `Q: … A: …`). Unanswered questions appear as `Q: … A (assumed): <default_assumption>`.
- `prompts/manager.md` placeholders: `{problem}`, `{context}`, `{rules}`, `{max_features}`, `{schema}`. The prompt rules are spec 5.3 and the contract rule from 5.13. The problem may contain `{` and `}`, so the template is filled with `format_map` and the problem is passed as a value. Never format the problem itself.

- [ ] **Step 1: Write failing tests**: `test_make_features_valid` (FakeLLM reply with 3 features → `ManagerPlan` with 3), `test_single_feature_problem` (1 feature accepted), `test_too_many_features_retried` (first reply has 9 features, second has 2 → 2; FakeLLM saw 2 calls), `test_depends_on_must_be_earlier` (invalid → retried), `test_problem_with_braces_is_safe` (problem `"use {name} and {{x}}"` reaches the prompt verbatim), `test_long_problem_truncated`, `test_feature_request_sections` (contract section present only when non-empty; answered vs assumed question lines).
- [ ] **Step 2: Run** `uv run pytest tests/test_manager.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** the schemas, `manager.py` and `prompts/manager.md`.
- [ ] **Step 4: Run** `uv run pytest tests/test_manager.py tests/test_schemas.py -q`. Expect PASS.
- [ ] **Step 5: Commit** `feat: manager agent splits a problem into features`.

### Task 5: Questions channel

**Files:**
- Create: `factory/questions.py`
- Test: `tests/test_questions.py`

**Interfaces:**
- Consumes: `Question` (Task 4; if Task 4 is not merged yet, define the import and use the exact field names above), `write_atomic` (Task 1), `RunLog`.
- Produces:
  ```python
  QUESTIONS_FILE = "questions.json"   # [{"id","question","default_assumption","blocking","asked_ts"}]
  ANSWERS_FILE = "answers.json"       # {"q1": "text", ...}
  @dataclass
  class AnswerSet:
      answers: dict[str, str]         # every question id -> final text (answer or default)
      answered: list[str]             # ids answered by a person
      defaulted: list[str]            # ids that fell back to default_assumption
  def post_questions(run_dir: Path, questions: list[Question], log: RunLog) -> None
  def save_answers(run_dir: Path, answers: dict[str, str]) -> None    # merges with existing, ignores unknown ids and blank text
  def read_answers(run_dir: Path) -> dict[str, str]
  def wait_for_answers(run_dir: Path, questions: list[Question], timeout_s: int, log: RunLog,
                       poll_s: float = 2.0, now=time.monotonic, sleep=time.sleep) -> AnswerSet
  ```
- `wait_for_answers` returns at once when no question is blocking. Otherwise it returns when every blocking question has an answer, or when the timeout runs out. Events: `questions_wait` (agent `"manager"`, fields `ids`, `timeout_s`, `deadline_ts` = wall-clock epoch) and `questions_done` (`answered`, `defaulted`). Non-blocking questions still pick up any answer present at return time.

- [ ] **Step 1: Write failing tests** (fake `now`/`sleep`): `test_no_blocking_returns_immediately_with_defaults`, `test_waits_until_blocking_answered` (answers file appears on the 3rd poll → returns, `answered == ["q1"]`), `test_timeout_uses_defaults`, `test_save_answers_merges_and_ignores_unknown_and_blank`, `test_events_logged`, `test_corrupt_answers_file_treated_as_empty`.
- [ ] **Step 2: Run** `uv run pytest tests/test_questions.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** `factory/questions.py`.
- [ ] **Step 4: Run** the tests again. Expect PASS.
- [ ] **Step 5: Commit** `feat: questions channel with timeout and defaults`.

### Task 6: Intake and delivery

**Files:**
- Create: `factory/intake.py`
- Test: `tests/test_intake.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass
  class Pristine:
      path: Path            # local pristine clone or the given local repo
      url: str | None       # original URL when given one (push target)
  def is_url(source: str) -> bool        # http(s)://, ssh://, git@host:, file://
  def repo_slug(source: str) -> str      # "github.com/acme/shop.git" -> "acme-shop"; safe for a dir name
  def resolve_repo(source: str, workspace_root: Path, ref: str | None = None) -> Pristine
  def deliver_branch(run_repo: Path, pristine: Path, branch: str) -> None   # pristine gets refs/heads/<branch> = run_repo HEAD
  def push_branch(run_repo: Path, url: str, branch: str) -> None
  def delivery_branch(run_id: str) -> str   # "factory/<run_id>"
  ```
- `resolve_repo`, given a URL: clone into `workspace_root/<slug>` if missing, otherwise `git fetch --all --tags`. If `ref` is given, `git checkout --detach <ref>` (a ref that is missing locally is tried as `origin/<ref>`). Given a path: it must be a git repo (`FactoryError` otherwise), and if `ref` is given it is checked out the same way. `deliver_branch` runs `git -C <pristine> fetch <run_repo> +HEAD:refs/heads/<branch>`, which leaves the pristine HEAD and working tree untouched. Every git call goes through `workspace._git` (errors → `FactoryError`).

- [ ] **Step 1: Write failing tests** (use `mini_repo` as an "upstream" and a `file://` URL to it): `test_is_url_cases`, `test_repo_slug_cases`, `test_resolve_url_clones_then_fetches` (second call does not re-clone; a new upstream commit becomes reachable), `test_resolve_path_not_git_raises`, `test_resolve_ref_checks_out`, `test_deliver_branch_leaves_pristine_head_and_status` (`snapshot(pristine)` unchanged, `git rev-parse factory/x` == run HEAD), `test_push_branch_to_file_url` (bare repo as remote).
- [ ] **Step 2: Run** `uv run pytest tests/test_intake.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** `factory/intake.py`.
- [ ] **Step 4: Run** the tests again. Expect PASS.
- [ ] **Step 5: Commit** `feat: repo intake from URL or path, delivery branch and push`.

### Task 7: Analyst and Test Writer for any stack

**Files:**
- Modify: `factory/agents/analyst.py`, `factory/agents/test_writer.py`, `factory/schemas.py` (`TestFiles.holdout_files`), `prompts/analyst.md`, `prompts/test_writer.md`, `prompts/test_writer_revise.md`
- Test: `tests/test_analyst.py`, `tests/test_test_writer.py`

**Interfaces:**
- Consumes: `StackProfile`, `is_test_path`, `count_test_decls` (Task 1).
- Produces:
  ```python
  # analyst.py
  RULES_CAP_CHARS = 12_000
  RULES_PATTERNS: list[str]  # spec 5.6 order: AGENTS.md, CLAUDE.md, .cursorrules, .cursor/rules/**, .github/copilot-instructions.md, CONTRIBUTING.md, **/SKILL.md, skills/**, docs/**/*standard*, docs/**/*guideline*
  def build_context(repo: Path, llm: LLMClient, cache_dir: Path, profile: StackProfile) -> str   # cache key: f"{head}-{profile.name}.md"
  def collect_rules(repo: Path, rules_dir: Path | None) -> str   # "### <path>\n<text>" blocks; factory rules_dir files first, then repo files; capped with a "[rules truncated]" marker
  def example_test(repo: Path, profile: StackProfile, max_lines: int = 60) -> str   # path + first lines of one existing test file (smallest non-empty), or ""
  # schemas.py
  class TestFiles(BaseModel):
      files: list[TestFile] = Field(min_length=1)
      holdout_files: list[TestFile] = []
  # test_writer.py
  @dataclass
  class WrittenTests:
      visible: list[Path]
      holdout: list[Path]
  def write_tests(plan: Plan, context: str, repo: Path, llm: LLMClient, feedback: str | None, retries: int,
                  profile: StackProfile, example: str) -> WrittenTests
  def revise_tests(plan, context, repo, llm, files: list[Path], failures: str, diff: str, retries: int,
                   profile: StackProfile) -> list[Path]     # visible files only, as today
  def remove_tests(paths: list[Path]) -> None              # unchanged
  ```
- The CONTEXT.md content changes: the `## Symbols` section uses Python `ast` for the python profile, and `profile.symbol_patterns` over `profile.source_exts` for any other stack (same 300-line cap). It adds `## Stack` (profile name, test command) and `## Example test file` (from `example_test`). The analyst prompt no longer says "pytest".
- New test path rule, replacing `test_factory_*.py`: the path is relative, has no `..`, matches `is_test_path(profile, path)`, its basename contains `factory` (case-insensitive), it does not exist yet, and it is unique across `files + holdout_files`. Hold-out files must also satisfy all of this, and must contain `holdout` in the basename.
- `prompts/test_writer.md`: language-neutral. It shows `{stack}`, `{test_cmd}`, `{example}`, `{hints}` (= `profile.test_writer_hints`). It asks for 1+ visible files and exactly one hold-out file with edge cases of the same acceptance criteria. It tells the model to use the plan's fixed contract names verbatim.

- [ ] **Step 1: Write failing tests**: `test_symbol_index_typescript` (regex index lists `export function add`, `export class Cart`), `test_context_cache_key_includes_profile`, `test_collect_rules_order_and_cap`, `test_collect_rules_empty`, `test_example_test_picks_existing_file`, `test_write_tests_node_paths_valid` (`src/factory_cart.test.ts` accepted; `src/cart.ts` rejected; name without "factory" rejected), `test_write_tests_returns_holdout` (holdout path must contain "holdout"), `test_holdout_optional`, `test_duplicate_path_across_groups_rejected`, `test_prompt_mentions_stack_and_example`. Update the existing Python test-writer tests to pass `BUILTIN["python-pytest"]` and `example=""`. Their path rule now comes from the profile; `tests/test_factory_x.py` is still valid.
- [ ] **Step 2: Run** `uv run pytest tests/test_analyst.py tests/test_test_writer.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the tests again. Expect PASS. Temporarily adapt the orchestrator call sites (python profile, `.visible`) so the full suite passes.
- [ ] **Step 5: Commit** `feat: language-neutral analyst (rules, example test) and test writer (hold-out files)`.

### Task 8: Stack resolution, install, baseline

**Files:**
- Create: `factory/stack_setup.py`, `prompts/stack_profile.md`
- Test: `tests/test_stack_setup.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 5.
- Produces:
  ```python
  class StackUnknown(FactoryError): ...
  @dataclass
  class StackResolution:
      profile: StackProfile
      baseline: TestResult
      source: Literal["override", "detected", "llm", "answer"]
      install_output: str
  def exclude_artifacts(repo: Path, profile: StackProfile) -> None          # append profile.excludes to .git/info/exclude (idempotent)
  def install(repo: Path, profile: StackProfile, timeout_s: int) -> tuple[bool, str]
  def try_profile(repo: Path, profile: StackProfile, run_dir: Path, settings: Settings) -> tuple[TestResult | None, str]  # None = rejected; str = why
  def resolve_stack(repo: Path, settings: Settings, llm: LLMClient, log: RunLog, run_dir: Path,
                    ask: Callable[[Question], str | None]) -> StackResolution
  ```
- Order (spec 5.2.1). If `settings.stack != "auto"`, use that profile (source `override`). If `settings.test_cmd` is set, apply `with_test_cmd` to the chosen or detected profile (source `override`). Otherwise try `detect_profiles` in order (`detected`). If none passes, ask the `planner` model for a `StackProfile` JSON, given the file list and the manifest contents of the root files (`package.json`, `pom.xml`, `build.gradle*`, `go.mod`, `Cargo.toml`, `*.csproj`, `Gemfile`, `pyproject.toml`, `requirements*.txt`, `Makefile`), each truncated to 4k chars. Retry once with the rejection reason as feedback (`llm`). If that fails too, `ask(Question(id="stack", question="What command runs the tests and writes a JUnit XML report? Use {junit} for the report path.", default_assumption="", blocking=True))`. A non-empty answer → `shlex.split` → `with_test_cmd` on the best detected profile, or on a generic profile (`source="answer"`). Otherwise raise `StackUnknown`.
- `try_profile` accepts a profile when `install` succeeds and the baseline is not crashed. An `empty` baseline is accepted.
- Python per-run venv (spec 5.2.4). For `python-pytest`, `install_cmds` stays empty and the tests run with the factory interpreter, as in the trial. Only if that baseline crashes with `ModuleNotFoundError`/`ImportError` in the output: create `run_dir/.venv` with `uv venv --python 3.12`, then `uv pip install --python <venv python> -e . pytest` (and `-r requirements*.txt` when present), then retry once with `python=<venv python>`. The chosen interpreter is returned in `StackResolution.profile` as a profile with `{python}` already rendered into `test_cmd`.
- Events (agent `"stack"`): `stack_try` (name, source, ok, reason), `stack` (name, source, test_cmd, baseline passed/failed/empty/crashed).

- [ ] **Step 1: Write failing tests** (fake profiles whose commands run small Python scripts; FakeLLM for the fallback): `test_override_used`, `test_test_cmd_override_applied`, `test_detected_python_on_mini_repo` (real pytest, source `detected`), `test_first_failing_profile_falls_through_to_next`, `test_llm_profile_accepted_after_retry`, `test_question_answer_used`, `test_all_fail_raises_stack_unknown`, `test_zero_test_repo_empty_baseline_accepted`, `test_install_excludes_artifacts_from_git` (after `exclude_artifacts`, a created `node_modules/x.js` is not in `changed_files`), `test_install_failure_rejects_profile`, `test_python_venv_fallback_on_import_error` (monkeypatch the venv creation and check it is attempted once).
- [ ] **Step 2: Run** `uv run pytest tests/test_stack_setup.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** `factory/stack_setup.py` and `prompts/stack_profile.md` (placeholders `{files}`, `{manifests}`, `{feedback}`, `{schema}`).
- [ ] **Step 4: Run** the tests again. Expect PASS.
- [ ] **Step 5: Commit** `feat: stack resolution with detection, LLM fallback and question`.

### Task 9: Per-feature pipeline (`run_feature`)

**Files:**
- Modify: `factory/orchestrator.py`, `factory/coders/base.py`, `factory/coders/aider_coder.py`, `factory/coders/openhands_coder.py`, `factory/agents/planner.py`, `prompts/planner.md`, `prompts/coder.md`
- Test: `tests/test_orchestrator.py` (rewritten around `run_feature`), `tests/test_coders.py`

**Interfaces:**
- Consumes: Tasks 1, 2, 3, 7, 8 (`install`).
- Produces:
  ```python
  @dataclass
  class FeatureContext:
      settings: Settings
      llm: LLMClient
      coder: CoderAdapter
      repo: Path
      run_dir: Path
      log: RunLog
      profile: StackProfile
      context: str
      rules: str
      checklist: str        # checklists/standards.md text
  @dataclass
  class FeatureOutcome:
      feature_id: str
      status: Literal["done", "partial", "failed"]
      start_sha: str
      end_sha: str
      loops: int
      new_passed: int
      new_total: int
      holdout_passed: int
      holdout_total: int
      reviewer_approved: bool | None
      summary: str          # one line, e.g. last failure summary head; used as retry feedback
  def run_feature(fc: FeatureContext, request: str, feature_id: str, index: int, total: int,
                  deadline: float, retry_feedback: str | None = None) -> FeatureOutcome
  # coders/base.py
  class CoderAdapter(ABC):
      read_files: list[Path] = []   # extra read-only context (rules); Aider passes each as --read
  # planner.py
  def make_plan(request: str, context: str, llm: LLMClient, retries: int, rules: str = "") -> Plan
  ```
- `deadline` is a `_now()` value. The feature stops at whichever comes first: `start + feature_budget_s` or `deadline`.
- Behaviour, building on today's `_execute` (spec 5.2.2, 5.2.3, 5.2.5, 5.5, 5.8, 5.9):
  - The **baseline** is the test run at feature start: `known_failing = baseline.failed`, with `green` meaning `r.green_except(known_failing)`. If the baseline crashes, the feature is `failed` with summary `"baseline crashed"`; the run-level loop handles that.
  - **New test ids** = `ids(after Test Writer) - baseline.ids`. A **compile-crash** after the Test Writer that satisfies `compile_crash_right_reason` is accepted. In that case `new_total = sum(count_test_decls)` over the new visible files, until the first non-crashed verify sets `new_total` to the set-difference count.
  - **Protected files**: `protected_violations(repo, tests_sha, profile)`.
  - **Commits** use the messages in spec 5.5. `{i}/{n}` is `index/total` (1-based). Tests: `factory: f{i}/{n} tests: <title>`. Green: `factory: f{i}/{n} green after loop <k>`. Done: `factory: f{i}/{n} done: <title>`. The title comes from the first line of `request` after `# Feature <id>: `.
  - **Secrets**: before each green-checkpoint commit, run `secrets.scan(repo, checkpoint_sha)`. Any hit counts as a failed verify: reset to the checkpoint, set feedback `"Remove these secrets; read them from configuration or environment instead:\n" + format_hits(hits)`, and log the `secrets_found` event (fields `hits=[f"{h.path}:{h.line} ({h.kind})"]`).
  - **Reviewer cap**: count rejections. When `rejections >= settings.reviewer_max_rejections` and the feature is green, it is `done` with `reviewer_approved=False`. Log `review_capped` with the unresolved required changes.
  - **Reviewer input**: the checklist is `fc.checklist + "\n\n## Repository and organiser rules\n" + fc.rules`, when rules are present. The Planner gets `rules`. `fc.coder.read_files` is set by `run_problem` (Task 11) to `[run_dir/"RULES.md"]`.
  - **Feature end**: `done` → commit `done`. `partial` (the checkpoint moved) → keep the tree at the last green checkpoint. `failed` → `reset_hard(repo, start_sha)`. Every event logged inside `run_feature` carries `feature=feature_id`.
  - **Coder prompt**: language-neutral. "Do not modify test files or test configuration" replaces the pytest wording.
  - **Dependency changes** (spec 5.2.4): if a Coder loop changed a file whose basename matches one of `profile.detect` (e.g. `package.json`, `pom.xml`), run `stack_setup.install(repo, profile, settings.install_timeout_s)` before verifying. An install failure counts as a failed verify, with the install output tail as feedback. Test: `test_manifest_change_triggers_reinstall`.
  - **Planner prompt**: rules that a test can check go into the acceptance criteria (spec 5.6).
- `run_pipeline` and `_execute` are deleted. Their tests are rewritten to call `run_feature` directly on `mini_repo` with `BUILTIN["python-pytest"]`, keeping every behaviour they protected: checkpoint and revert, protected files, the right-reason repair, the mid-run revision, the reviewer outage, budgets, never leaving a half-applied tree. `test_baseline_red_stops` becomes `test_known_failing_baseline_tests_are_ignored`. Run-level tests (report, reporter, pristine check) move to Task 11.

- [ ] **Step 1: Write failing tests**: `test_feature_done_first_loop`, `test_known_failing_baseline_tests_are_ignored`, `test_new_ids_by_set_difference` (new tests in a file not under `tests/` but matching the profile still count), `test_compile_crash_tests_accepted_and_counted_statically` (a fake profile whose crash output names the new test file), `test_secret_in_green_state_reverted_with_feedback` (the FakeCoder adds `AKIA...`; the next feedback names file:line and not the value; the events contain no key), `test_reviewer_cap_marks_done_unapproved`, `test_failed_feature_resets_to_start`, `test_partial_keeps_last_checkpoint`, `test_feature_deadline_stops`, `test_events_carry_feature_id`, `test_commit_messages_have_feature_prefix`, `test_aider_passes_read_files` (in `tests/test_coders.py`: the argv contains `--read <path>`). Port the trial's orchestrator tests as described above.
- [ ] **Step 2: Run** `uv run pytest tests/test_orchestrator.py tests/test_coders.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the tests again. Expect PASS. Then run the full suite. `cli.cmd_run` and `evals` still referencing `run_pipeline` may be stubbed to raise `NotImplementedError` until Tasks 11 and 15; mark their tests `xfail(reason="replaced in Task 11/15", strict=True)` and list them in the commit message.
- [ ] **Step 5: Commit** `feat: per-feature pipeline (known-failing baseline, set-difference ids, secrets, reviewer cap)`.

### Task 10: Hold-out tests

**Files:**
- Modify: `factory/orchestrator.py`
- Test: `tests/test_orchestrator.py`

**Interfaces:**
- Consumes: `WrittenTests.holdout` (Task 7), `run_feature` (Task 9), `missing_symbols` (Task 2).
- Produces: the `FeatureOutcome.holdout_passed/holdout_total` values; events `holdout_stashed` (`files`), `holdout_check` (`loop`, `passed`, `failed`, `crashed`, `failed_names`), `holdout_committed`, `holdout_not_committed` (`reason`).
- Behaviour (spec 5.7):
  - After the right-reason check passes, which includes the hold-out files, move the hold-out files to `run_dir/holdout/<feature_id>/<same relative path>` before the `tests` commit.
  - Whenever the visible tests are green (after a green checkpoint), copy the hold-out files in, run the suite, then delete them again. The hold-out ids are `ids(with holdout) - ids(visible run)`. If there is a crash and `compile_crash_right_reason` holds, the feedback is `"hidden checks do not compile: missing " + ", ".join(missing_symbols(output, profile))`. Otherwise the feedback is `f"{n} hidden checks fail: " + ", ".join(test names only)`.
  - When the hold-out is red, the visible checkpoint stays and the loop continues. Review happens only once the hold-out is green, or when no hold-out exists.
  - On `done`, copy the hold-out files in and commit `factory: f{i}/{n} hold-out tests` before the `done` commit.
  - On cap or budget with the hold-out red, they are not committed.
  - Hold-out files are never present in the repo while the Coder runs. Assert this in a test via a FakeCoder edit that checks `exists()`.

- [ ] **Step 1: Write failing tests**: `test_holdout_absent_while_coder_runs`, `test_holdout_failure_feeds_names_not_code` (the feedback contains the test name and not a line of the hold-out file), `test_holdout_green_then_committed`, `test_holdout_red_at_cap_not_committed`, `test_no_holdout_proceeds`, `test_holdout_compile_crash_feedback_lists_symbols`.
- [ ] **Step 2: Run** `uv run pytest tests/test_orchestrator.py -q -k holdout`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the full orchestrator tests. Expect PASS.
- [ ] **Step 5: Commit** `feat: hold-out tests hidden from the coder`.

### Task 11: Run-level loop, state, resume, delivery, CLI run/resume

**Files:**
- Create: `factory/state.py`
- Modify: `factory/orchestrator.py`, `factory/cli.py`, `factory/workspace.py` (`snapshot` ignores refs; `RunPaths` gains `state`, `problem`, `features`, `rules`)
- Test: `tests/test_state.py`, `tests/test_run_problem.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 4, 5, 6, 7, 8, 9, 10, 12 (`write_status`).
- Produces:
  ```python
  # state.py
  class FeatureState(BaseModel):
      id: str
      title: str
      status: Literal["pending", "running", "done", "partial", "failed"] = "pending"
      attempts: int = 0
      start_sha: str | None = None
      end_sha: str | None = None
      new_passed: int = 0
      new_total: int = 0
      holdout_passed: int = 0
      holdout_total: int = 0
      reviewer_approved: bool | None = None
      summary: str = ""
  class RunState(BaseModel):
      run_id: str
      problem_path: str
      repo_source: str
      pristine: str
      url: str | None
      ref: str | None
      profile: StackProfile | None = None
      start_sha: str = ""
      last_green_sha: str = ""
      delivery_branch: str = ""
      features: list[FeatureState] = []
      verdict: str | None = None
  def load_state(run_dir: Path) -> RunState
  def save_state(run_dir: Path, state: RunState) -> None   # write_atomic, state.json
  # orchestrator.py
  Verdict = Literal["full_green", "partial", "no_progress", "stack_unknown", "error"]
  @dataclass
  class RunOutcome:
      run_id: str
      verdict: Verdict
      final_sha: str
      features: list[FeatureState]
      paths: RunPaths
      delivery_branch: str
  def run_problem(problem_path: Path, repo_source: str, settings: Settings, ref: str | None = None,
                  llm: LLMClient | None = None, coder: CoderAdapter | None = None, run_id: str | None = None,
                  start_reporter: bool = True) -> RunOutcome
  def resume_run(run_id: str, settings: Settings, llm: LLMClient | None = None,
                 coder: CoderAdapter | None = None, start_reporter: bool = True) -> RunOutcome
  ```
- `run_problem` order (spec 5.1):
  1. preflight
  2. `resolve_repo`
  3. pristine snapshot
  4. `create_run`
  5. copy the problem into `run_dir/problem.md`
  6. log `run_start` (fields: `run_id`, `problem`, `repo_source`, `pristine_sha`, `team`)
  7. start the reporter
  8. `resolve_stack`, with `ask` = post a question plus `wait_for_answers`. On `StackUnknown`: verdict `stack_unknown`.
  9. `build_context` and `collect_rules`, writing `RULES.md`
  10. `make_features`, written to `features.json`
  11. log `manager` (`features=[{id,title}]`, `questions=n`)
  12. questions: if `settings.ask_questions`, `post_questions` and `wait_for_answers`; otherwise defaults
  13. save the initial state
  14. per feature: `feature_start` (`index`, `total`, `id`, `title`) → `run_feature` → `feature_end` (`id`, `status`, `new_passed`, `new_total`, `holdout_passed`, `holdout_total`) → state update → `deliver_branch` (best effort) → `push_branch` if `settings.push` and a URL is present (best effort, event `push` with `ok`/`error`)
  15. retry pass (if `retry_failed_features` and budget remains): each `failed`/`partial` feature once more, in order, with its `summary` as `retry_feedback`
  16. verdict: `full_green` if all features are done; `partial` if any feature is done or partial; else `no_progress`
  17. pristine check: HEAD and status unchanged, else `error`
  18. `run_end` (`verdict`, `final_sha`, `features_done`, `features_total`, `delivery_branch`)
  19. report, then the final status
- `KeyboardInterrupt`/exception during a feature: reset to that feature's last green checkpoint (already guaranteed inside `run_feature`). The state keeps that feature as `running`. `run_end` is logged with verdict `error`, then the exception is re-raised.
- `resume_run` loads the state, resets the run copy to `last_green_sha` (or `start_sha`), and logs `run_resume`. Features already `done` are skipped. A feature whose status is `running`, `failed`, `partial` or `pending` is run again. The run gets a fresh `run_budget_s`, and the questions and the Manager are not repeated (`features.json` and `answers.json` are reused).
- `report.md` (rewrite `write_report`): verdict, delivery branch and how to check it out (`git -C <pristine> checkout factory/<run_id>`), stack, a per-feature table (id, title, status, attempts, new passed/total, hold-out passed/total, reviewer), questions with answered or assumed values, known-failing baseline tests, secrets findings, usage, and test quality (the trial section, per feature).
- CLI:
  `factory run --problem FILE [--request FILE (alias)] [--repo URL_OR_PATH] [--ref REF] [--stack NAME] [--test-cmd "CMD"] [--coder aider|openhands] [--push] [--no-questions] [--run-id ID] [--team NAME]`. With no `--repo`, `settings.target_repo` is used. Prints the verdict, run dir, report and delivery branch. Exit codes: `full_green`/`partial` → 0, `no_progress` → 2, else 1.
  `factory resume RUN_ID`. Same output and exit codes.

- [ ] **Step 1: Write failing tests** in `tests/test_state.py` (round trip; atomic write) and `tests/test_run_problem.py` (FakeLLM with `stack`-free python `mini_repo`, scripted `manager`, `planner`, `test_writer`, `reviewer` replies; FakeCoder):
  - `test_two_features_both_done_full_green`
  - `test_second_feature_fails_first_kept_partial`
  - `test_feature_n_tests_protect_feature_1` (the coder edits f1's test during f2 → violation)
  - `test_retry_pass_reattempts_failed_once`
  - `test_blocking_question_waits_then_defaults` (`question_timeout_s=0`)
  - `test_no_questions_flag_skips_wait`
  - `test_delivery_branch_created_in_pristine`
  - `test_push_failure_is_not_fatal`
  - `test_pristine_head_change_is_error`
  - `test_resume_skips_done_and_retries_running`
  - `test_stack_unknown_verdict`
  - `test_zero_test_repo_proceeds`
  - `test_run_budget_stops_before_next_feature`
  - `test_report_has_feature_table_and_branch`
  - `test_interrupt_leaves_checkpoint_and_running_state`

  In `tests/test_cli.py`: `test_run_flags_reach_run_problem` (monkeypatched), `test_resume_command`, `test_no_progress_exit_code_2`. Remove the Task 9 `xfail` markers for the CLI.
- [ ] **Step 2: Run** `uv run pytest tests/test_state.py tests/test_run_problem.py tests/test_cli.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the full suite. Expect PASS, apart from the evals `xfail`s, which Task 15 removes.
- [ ] **Step 5: Commit** `feat: problem-to-features run loop with state, resume, delivery branch and push`.

### Task 12: Status report (slide 20) and richer status.json

**Files:**
- Create: `templates/status.md`
- Modify: `factory/reporter.py`
- Test: `tests/test_reporter.py`

**Interfaces:**
- Consumes: `Settings` fields (Task 1); the event kinds listed in Tasks 5 and 11 (`run_start`, `stack`, `manager`, `questions_wait`, `questions_done`, `feature_start`, `feature_end`, `baseline`, `verify`, `holdout_check`, `llm_call`, `run_end`, `run_resume`) and the `feature` field on per-feature events.
- Produces:
  ```python
  STATION = {"orchestrator": "build", "stack": "understand", "analyst": "understand", "manager": "understand",
             "planner": "plan", "test_writer": "test", "coder": "build", "verifier": "verify", "reviewer": "review"}
  def build_status(events: list[dict], now: datetime, commits: int | None = None,
                   prices_per_mtok: dict[str, float] | None = None) -> dict
  def render_status_md(status: dict, template: str, team: str, local_time: str) -> str
  def count_commits(repo: Path, start_sha: str) -> int | None        # git rev-list --count start..HEAD; None on error
  def write_status(run_dir: Path, runs_root: Path, team: str = "ai-factory",
                   export_path: Path | None = None, prices_per_mtok: dict[str, float] | None = None) -> dict
  ```
- `status.json` keeps every current key and adds: `team`, `task_index`, `task_total`, `task_title`, `station`, `tests_passed`, `tests_total`, `commits`, `cost_usd`, `stuck_on`, `features` (`[{id,title,status}]` from `manager`, `feature_start` and `feature_end`), `questions` (open ids with `deadline_ts`), `delivery_branch`. `write_status` writes `status.json`, `status.md`, `runs_root/latest-status.json`, `runs_root/latest-status.md`, and `export_path` if set (best effort).
- Field rules are in spec 5.10. Pinned strings:
  - the task line before the Manager finishes: `0 of ? · understanding the problem`
  - after `run_end`: `<done> of <total> done`
  - the station after `run_end`: `done`
  - the `tests` line: `"{passed} of {total} passing"` (from the last of `baseline`/`verify`/`holdout_check`), or `"not run yet"`
  - the `cost` line: `"${usd:.2f} so far · {tokens} tokens"`
  - the `stuck on` priority order:
    1. `waiting for answers (q1, q2), {m}m left`
    2. `rate limited by the model provider` (a rate-limit error in the last 300 s)
    3. `feature {id} failed: {summary}` (the last `feature_end` with status `failed`, within the last 600 s)
    4. `error: {text}` (only after a `run_end` with an error)
    5. `nothing`
- `templates/status.md` is exactly the slide-20 block with `{team} {time} {task} {station} {tests} {commits} {cost} {stuck}` placeholders. `commits` renders as `"{n} so far"`.
- The reporter CLI takes `--interval` (= `status_interval_s`), `--runs-root`, `--team` and `--export`. Its prices come from settings loaded inside. The orchestrator's `_start_reporter` passes them (Task 11 consumes this).

- [ ] **Step 1: Write failing tests**: `test_render_matches_slide_shape` (exact expected text for a sample status), `test_task_line_before_manager`, `test_task_line_during_feature`, `test_station_mapping`, `test_tests_line_from_last_verify`, `test_cost_line_with_prices`, `test_stuck_waiting_for_answers`, `test_stuck_rate_limited_recent_only`, `test_stuck_nothing`, `test_write_status_writes_md_and_export`, `test_export_failure_is_ignored`, `test_count_commits`. Existing reporter tests stay green; only `reporter_interval_s` is renamed.
- [ ] **Step 2: Run** `uv run pytest tests/test_reporter.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the tests again. Expect PASS.
- [ ] **Step 5: Commit** `feat: slide-20 status report from the run itself`.

### Task 13: Control screen API and job manager

**Files:**
- Create: `factory/ui_server.py`
- Modify: `factory/cli.py` (`ui` subcommand uses `ui_server.make_server`; adds `--host`; removes `UIHandler`)
- Test: `tests/test_ui_server.py` (replaces the UI tests in `tests/test_cli.py`)

**Interfaces:**
- Consumes: the `factory run` / `factory resume` CLI flags (Task 11), `status.json` keys (Task 12), `save_answers` (Task 5), `_kill_tree` logic (`coders/base.py`), `write_atomic`.
- Produces:
  ```python
  @dataclass
  class StartRequest:
      problem: str            # required, 1..200_000 chars
      repo: str               # required, <= 500 chars, no newlines
      ref: str | None = None
      stack: str = "auto"     # "auto" or a BUILTIN key
      test_cmd: str | None = None   # shlex-split
      coder: str | None = None      # "aider" | "openhands"
      push: bool = False
      team: str | None = None
      no_questions: bool = False
  class JobManager:
      def __init__(self, settings: Settings, spawn=subprocess.Popen, project_root: Path = ROOT): ...
      def start(self, req: StartRequest) -> str          # returns run_id; raises Busy if a run is active, ValueError if invalid
      def resume(self, run_id: str) -> None              # raises Busy / KeyError
      def stop(self, run_id: str) -> bool
      def active(self) -> dict | None                    # {"run_id","pid","started_ts"} if the process is alive and run_end not logged
  def is_pid_alive(pid: int) -> bool                    # Windows: tasklist /FI "PID eq n"; else os.kill(pid, 0)
  def make_server(settings: Settings, host: str = "127.0.0.1", port: int = 8765, jobs: JobManager | None = None) -> ThreadingHTTPServer
  ```
- `start` writes the problem to `runs_root/_inbox/<run_id>.md` and builds `run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{slug(first line of problem, 30 chars)}"`. It spawns `[sys.executable, "-m", "factory.cli", "run", "--problem", <inbox file>, "--repo", repo, "--run-id", run_id, ...optional flags]` with `cwd=project_root`, output to `runs_root/<run_id>.console.log`, and a new process group (`start_new_session` on POSIX; `CREATE_NEW_PROCESS_GROUP` on Windows). It records `runs_root/active.json`.
- Routes:
  - `GET /`, `/app.js`, `/app.css`: from `ui/`.
  - `GET /api/runs`: `[{run_id, verdict, features_done, features_total, elapsed_s, started_ts}]`, newest first, from each run dir's `status.json`.
  - `POST /api/runs`: JSON `StartRequest` → `201 {"run_id"}`. Returns `409` when busy and `400` with `{"error"}` when invalid.
  - `GET /api/runs/<id>`: `status.json`, plus `questions` (from `questions.json`) and `answers`.
  - `GET /api/runs/<id>/events?after=N`: `{"events": [...], "next": M}`, at most 200 per call.
  - `GET /api/runs/<id>/status.md` and `/report.md`: `text/plain` (`404` if missing).
  - `GET /status.md`: `runs_root/latest-status.md`.
  - `POST /api/runs/<id>/answers` (`{"q1": "..."}`).
  - `POST /api/runs/<id>/stop`.
  - `POST /api/runs/<id>/resume`.
  - `GET /api/active`.
- Request bodies are capped at 256 KB (`413`). `<id>` must match `^[\w.-]+$` and exist under `runs_root` (`404`), which prevents path traversal. The server binds to `127.0.0.1` by default. The CLI command is `factory ui [--host H] [--port P]`.

- [ ] **Step 1: Write failing tests** (real `ThreadingHTTPServer` on port 0, with a fake `spawn` that records argv and returns an object with `pid`):
  - `test_start_spawns_cli_with_flags`
  - `test_start_validates_input` (empty problem, a newline in repo, unknown stack, unknown coder → 400)
  - `test_busy_returns_409`
  - `test_dead_pid_is_not_active` (`active.json` with a dead pid → `active()` is None and start succeeds)
  - `test_run_end_logged_is_not_active`
  - `test_list_runs_newest_first`
  - `test_get_run_includes_questions_and_answers`
  - `test_post_answers_saved`
  - `test_events_after_paging`
  - `test_status_md_and_report_404`
  - `test_path_traversal_rejected` (`/api/runs/..%2f..`)
  - `test_body_too_large_413`
  - `test_stop_kills_process_tree` (monkeypatch the kill function)
  - `test_resume_spawns_resume`
  - `test_static_files_served`
- [ ] **Step 2: Run** `uv run pytest tests/test_ui_server.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run** the full suite. Expect PASS.
- [ ] **Step 5: Commit** `feat: control screen API and job manager`.

### Task 14: Control screen front end (Coditas brand)

**Files:**
- Modify: `ui/index.html`
- Create: `ui/app.js`, `ui/app.css`
- Test: `tests/test_ui_assets.py`

**Interfaces:**
- Consumes: the API of Task 13 (exact routes and JSON keys above).
- First load the skill `coditas-brand:coditas-web` and follow its colours, type, spacing and components. No external network assets: any font not bundled falls back to a system stack. Plain JS, with no build step and no framework.
- Views (spec 5.11):
  - **New run** form: problem textarea plus a `.md`/`.txt` file picker that fills it; repo; ref; stack select (`auto` plus the BUILTIN names, hard-coded list); test command; coder select; push toggle (default off); team; "skip questions" checkbox; Start.
  - **Run view**, polling `GET /api/runs/<id>` every 2 s and the events every 2 s:
    - header with run id, verdict chip, elapsed and budget left;
    - the slide-20 status block (`GET .../status.md`);
    - a feature list with status chips (pending, running, done, partial, failed);
    - tiles for station, tests, commits and tokens;
    - a questions panel showing each open question, its default assumption, an answer box, and a countdown to `deadline_ts`;
    - an event tail (last 50, newest at the bottom; agent, kind and key fields);
    - delivery branch with a copy button;
    - Stop (with a confirm step inside the page, never `window.confirm`), Resume, Open report.
  - **Runs** list: newest first; click to open.
- Errors from the API (`400`, `409`) show inline in the form. The run view keeps working when a poll fails, showing an "updates paused" note.
- Do not use `innerHTML` with server data; use `textContent`.

- [ ] **Step 1: Write failing tests** in `tests/test_ui_assets.py`: `test_index_references_app_js_and_css`, `test_app_js_uses_only_known_routes` (every `/api/` string in `app.js` is in the Task 13 route list), `test_no_innerhtml_with_data` (`app.js` has no `innerHTML =`), `test_no_external_urls` (no `http://` or `https://` in the three files, except in comments), `test_no_window_confirm`.
- [ ] **Step 2: Run** `uv run pytest tests/test_ui_assets.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** the three files.
- [ ] **Step 4: Run** the tests again. Expect PASS. Then check it manually: `uv run factory ui`, open `http://127.0.0.1:8765/`, and start a run against `mini_repo`-like local repo with the proxy down. The run should fail fast with the preflight error shown in the run view. Take a screenshot (browser automation if available) and check the layout against the brand.
- [ ] **Step 5: Commit** `feat: Coditas-branded control screen`.

### Task 15: Evals for any stack, TS practice repo, multi-feature problem

**Files:**
- Modify: `factory/evals.py`, `factory/cli.py` (`setup`), `tests/test_evals.py`, `tests/test_eval_assets.py`, `evals/validate_hidden_tests.py`
- Create: `evals/requests/<stem>.toml` (optional per-eval settings), `evals/repos/ts-shop/**` (source of a small TypeScript + Jest + ts-jest library: about 150-300 lines of source and 6-10 passing tests; the builder writes it), `evals/requests/11-ts-*.md`, `evals/requests/12-ts-*.md`, `evals/hidden_tests/11-ts-*/`, `evals/hidden_tests/12-ts-*/`, `evals/requests/05-multi-feature.md`, `evals/hidden_tests/05-multi-feature/`

**Interfaces:**
- Consumes: `run_problem` (Task 11), `run_tests` (Task 2), `resolve_stack` (Task 8).
- Produces:
  ```python
  class EvalSpec(BaseModel):            # from evals/requests/<stem>.toml, all optional
      repo: str | None = None           # default settings.target_repo
      ref: str | None = None
      hidden_dest: str = "tests/hidden" # where hidden tests are copied for scoring
  def load_eval_spec(stem: str) -> EvalSpec
  def score_run(outcome: RunOutcome, hidden_dir: Path, settings: Settings, profile: StackProfile,
                hidden_dest: str, request: str | None = None) -> EvalRow
  ```
- Scoring: run the suite once before copying the hidden tests (ids_before), copy them to `hidden_dest`, then run again. Hidden ids = `ids_after - ids_before`. On a crash, count with `count_test_decls` over the hidden files. Evals always run with `ask_questions=False`. `EvalRow` gains `features_done` and `features_total`; the table gains a `features` column.
- `factory setup` also prepares `workspace/ts-shop`: copy `evals/repos/ts-shop`, `git init`, commit, `npm ci` (or `npm install`, committing the generated `package-lock.json` in the source dir during this task), then run its tests once through the `node-jest` profile and print passed/failed.
- The TS requests: one adds a new exported function, and one adds a method to an existing class. Both use type-checked ts-jest, so missing symbols are compile errors (spec 5.2.5). Hidden tests are 5-8 each, and `evals/validate_hidden_tests.py` gains a Node mode: the hidden tests must fail on the pristine repo and pass on a reference solution kept in `evals/reference/<stem>.patch`.
- `05-multi-feature.md` is a TinyDB problem with 3 small features. Builder's choice, for example a `Query.length_between` test, `Table.count_where` and `TinyDB.first`; each must be independently checkable. It has 3 hidden test files, 4-6 tests each, validated the same way as the existing ones.

- [ ] **Step 1: Write failing tests**: `test_score_by_set_difference_node_like` (a fake profile and fake runs), `test_eval_spec_defaults_and_toml`, `test_hidden_crash_counts_statically`, `test_eval_rows_have_features`, `test_ts_shop_assets_present` (package.json has jest, ts-jest and typescript; `jest.config` uses ts-jest; tests exist), `test_multi_feature_assets`. Remove the Task 9 `xfail` markers on the evals.
- [ ] **Step 2: Run** `uv run pytest tests/test_evals.py tests/test_eval_assets.py -q`. Expect FAIL.
- [ ] **Step 3: Implement** it, including the TS repo, the requests, the hidden tests and the reference patches.
- [ ] **Step 4: Run** `uv run python evals/validate_hidden_tests.py`. Expect every hidden test to fail on the pristine repo and pass with the reference. Then run `uv run factory setup`, which should print a green TS baseline. Then run `uv run pytest -q`. Expect PASS.
- [ ] **Step 5: Commit** `feat: stack-aware evals, TypeScript practice repo, multi-feature problem`.

### Task 16: Docs

**Files:**
- Modify: `README.md`, `docs/SATURDAY-BUILD-GUIDE.md`, `NOTES-for-saturday.md`
- Create: `rules/README.md` (what to drop here: the organisers' skills pack, as markdown)

Content:
- **README**: what v2 does, and the quick start. Proxy, then `factory ui`, then paste the problem and repo, then Start. Or use the CLI (`factory run --problem ... --repo ...`, `factory resume ...`). Where the results end up (the 3 places in spec 5.13).
- **Guide**: a new top section, "Saturday with v2", covering:
  - the kickoff checklist: install toolchains, put the free-model keys in `.env`, fill `litellm.yaml`, drop rules into `rules/`, set `team_name`, `run_budget_s` and `status_export_path`, then dry-run on the TS and TinyDB evals;
  - the reveal-time steps;
  - what to do when the run is stuck: answer a question, Stop and Resume, or override the test command.

  Mark section 3.12 as "implemented in `factory/stacks.py`". Keep the trial lessons.
- **NOTES**: open questions for the organisers. How they collect the code, how the status report is collected, and their free-model sources.

- [ ] **Step 1: Write the docs.** Every command shown must exist in `factory/cli.py`. Check with `uv run factory --help` and `uv run factory run --help`.
- [ ] **Step 2: Commit** `docs: v2 quick start, Saturday steps, rules folder`.

### Task 17: End-to-end runs (controller, real models)

Uses free-tier quota: run in this order and stop if the OpenRouter daily limit is hit (resets 05:30 IST).

- [ ] **Step 1:** In one terminal, run `uv run factory proxy`. In another, run `uv run factory eval --only 01-pluck 02-between-query`. Expect both rows `full_green` and 14/14 hidden (the trial regression bar).
- [ ] **Step 2:** Run `uv run factory eval --only 11-ts-<stem>`. Expect a TS run that resolves `node-jest`, gets past the compile-crash right-reason check, and scores at least 1 hidden test.
- [ ] **Step 3:** Run `uv run factory eval --only 05-multi-feature`. Expect 3 features attempted, at least 2 done, `status.md` written in the slide-20 shape, and the delivery branch present in `workspace/tinydb`.
- [ ] **Step 4:** From the control screen: start a run on TinyDB with a small 2-feature problem, answer one question, Stop mid-run, then Resume. Expect the resumed run to skip the done feature and finish.
- [ ] **Step 5:** Record the results (eval tables, tokens, minutes) in `NOTES-for-saturday.md`, commit `docs: v2 end-to-end results`, and push to `origin main`.
