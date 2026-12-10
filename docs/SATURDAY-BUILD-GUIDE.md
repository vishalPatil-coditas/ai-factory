# Saturday on-site build guide (FIRST DRAFT)

AIFwd Buildathon, Saturday 12 Dec 2026. Team of 3. Code freeze 3:30 pm.

**The point:** build a small, boring, deterministic "software factory" on site. A Python script runs 7 agents in a fixed order. A test runner (not an LLM) decides green. Git checkpoints make every failure cheap. Every model call goes through one OpenAI-compatible proxy. By **12:00** the factory must take one trivial feature request end to end. Everything after that is making it pass more often and look better.

This guide describes the trial factory we built on Wednesday (TinyDB as the target, Python 3.12). You will rebuild it on site, mostly without reusing its code. Use Claude Code to write the code. The design, the rules and the traps below are what you carry over.

> Open question for organisers: may we bring prompts, schemas and notes? Until answered, treat this guide as "read it, then write your own". See section 7.

---

## 1. The design in one picture

```
feature request (.md)
      |
 [1 Analyst]  tree + symbol index + 1 cheap LLM summary  -> CONTEXT.md (cached by git HEAD)
      |
 [2 Planner]  JSON plan, validated                        -> plan.json (<= 6 small tasks)
      |
 baseline: run ALL existing tests; if red -> stop "baseline_red"
      |
 [3 Test Writer]  new tests that must FAIL for the RIGHT reason -> commit "factory: tests"
      |
      +--------------------------------------------------------------+
      |                                                              |
 [4 Coder]  (Aider / OpenHands) edits source, one call per task      |
      |                                                              |
 protected-files check --violation--> reset to checkpoint ---------->+
      |                                                              |
 [5 Verifier] pytest -> junit XML (script, not an LLM)               |
      |  regression / lower new-pass count -> reset to checkpoint -->+
      |  ok -> commit "green" checkpoint                             |
      |  not all green -> failure summary back to Coder ------------>+
      |  all green
 [6 Reviewer] diff vs standards checklist
      |  rejected -> required changes back to Coder (counts as a loop) -> +
      |  approved -> verdict full_green
 final reset to last checkpoint, report.md

 [7 Reporter] separate background process, writes status.json every 60 s
 Every LLM call (all agents, Aider, OpenHands) -> ONE proxy (LiteLLM) -> event models
```

Loop cap: 5. One loop = Coder over all tasks, then one Verifier run.

### The 5 rules that made it work

1. **Deterministic orchestrator.** Plain Python, fixed order, no LLM decides what runs next. Agents only fill in text or code.
2. **Only the Verifier decides green.** It reads the junit XML, never the console text. A crash, timeout, empty report or odd exit code means red.
3. **Pre-existing tests are read-only.** Any change to a test file, `conftest.py`, pytest config, or any added `skip`/`xfail` is reverted and counted as a failed loop.
4. **Git checkpoint per green state, and revert.** The working copy is always left at the last verified checkpoint. Any worse state is `git reset --hard` plus `git clean -fd`.
5. **Every model call goes through one proxy.** One base URL and one alias per role (`planner`, `reviewer`, `cheap`, `coder`). Swapping models on site is a one-file edit. Usage and rate limits are visible in one place.

---

## 2. Build order with time boxes, per developer

Milestone that matters: **12:00, one trivial feature request goes request to green commit, end to end.**

| Time | Dev 1: pipeline | Dev 2: agents | Dev 3: quality |
|---|---|---|---|
| 9:00-9:45 kickoff | Note the codebase language, size, test command. Start the proxy with the event endpoint and model names. | Note model names, context sizes, rate limits. Read the skills pack. | Note the status-trigger format and how feature requests are given. Pull the standards. |
| 9:45-10:30 plan | Agree interfaces: plan JSON schema, `TestResult`, events. Repo and `uv` project skeleton. | Draft the Planner prompt and schema; try it by hand on the real repo. | Write the first standards checklist from the organisers' standards. Write 3 own feature requests (easy, medium, multi-file). |
| 10:30-12:00 skeleton | Orchestrator (straight line, no loop yet), workspace helpers, Verifier (junit). | Analyst (tree + symbols, no LLM yet), Planner with JSON retry, Coder adapter. | Standards file, request runner script, event log. Check how the Coder behaves on the real repo. |
| **12:00 milestone** | Trivial request ends in a green commit. | Same run, prompts good enough for 1 file. | Verify the run from a clean checkout. |
| 12:00-1:30 make it pass | Fix loop, checkpoint + revert, protected files, timeouts. | Test Writer with right-reason check and one repair; Coder feedback prompt. | Run own requests, record failures, tell Dev 1/2 which traps hit. |
| 1:30 | **Checkpoint push** (everyone commits and pushes whatever is green). | | |
| 1:30-3:00 quality | Cost counters, mid-run test revision, clean-checkout script. | Analyst cache and LLM summary; tune prompts on the failures Dev 3 logged. | Reviewer vs checklist, Reporter on status triggers, UI page, eval runner. |
| 3:00-3:25 dry runs | Run from a clean clone on the Mac. | Fix prompt regressions only. | Run all own requests, fill the results table. |
| 3:25 | Final commit and push. | | |
| 3:30 | **Code freeze.** | | |

### Minimal version first (skip these until the milestone works)

| Part | Minimal version | Skip until it works |
|---|---|---|
| Orchestrator | Straight line: analyst, plan, coder once, verify, commit | Loop cap, revert, reporter process, mid-run revision |
| Verifier | `pytest --junitxml`, parse passed/failed, crash is red | Right-reason classifier, lint, protected-files diff scan |
| Git helpers | `commit_all`, `reset_hard`, `head`, `diff` | Ignore rules, snapshot checks |
| Analyst | File tree + `ast` public symbols, no LLM | LLM summary, cache |
| Planner | One call, JSON validated, 1-2 tasks | Retry on bad JSON beyond 3 tries |
| Test Writer | One call writes `tests/test_factory_*.py` | Repair loop, mid-run revision |
| Coder | Aider with the flags in section 3 | OpenHands (only after Aider works end to end) |
| Reviewer | Skip, always approve | Real review loop |
| Reporter | Write `status.json` once at the end | Background process, UI |
| Eval runner | A shell loop over your own requests | Scoring table, hidden-test copy-in |

---

## 3. Each part, minimal spec

Settings that worked (trial `factory.toml`): `fix_loop_cap = 5`, `test_writer_repairs = 2`, `test_revision_after_loops = 2`, `json_retries = 3`, `coder_timeout_s = 300`, `reporter_interval_s = 60`, `test_cmd = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider"]`.

### 3.1 Orchestrator (Dev 1)

- **In:** request `.md`, settings. **Out:** a verdict, final sha, `events.jsonl`, `report.md`.
- **Verdicts:** `full_green`, `partial` (some checkpoint moved), `no_progress`, `baseline_red`, `error`.
- Work in a **throwaway clone** of the target repo (see 3.3). Record the pristine repo's HEAD and `git status` before and after; if they changed, verdict is `error`.
- Order: analyst, baseline run (red means stop), plan, Test Writer, commit "factory: tests", loop.

Loop logic:

```
checkpoint = tests_commit ; best_new = passing new tests at that point
for loop in 1..cap:
    for task in plan.tasks: coder.run(task, plan, repo, feedback)
    if protected_violations(repo, tests_commit): reset(checkpoint); feedback = violations; continue
    r = run_tests(...)
    old_ok = not r.crashed and baseline.passed <= r.passed       # no pre-existing test lost
    if old_ok and lint_ok and new_passed(r) >= best_new:
        if tree changed: checkpoint = commit("factory: green after loop N")
        best_new = new_passed(r)
        if r.all_green:
            review = reviewer(diff vs base)
            if approved: verdict = full_green; break
            feedback = "Reviewer requires: ..." ; continue
        feedback = summarize_failures(r)
    else:
        feedback = summarize_failures(r); reset(checkpoint)       # revert-to-green
reset(checkpoint) at the end        # tree is ALWAYS a verified checkpoint
```

Rules that matter:
- **Checkpoint only when the tree changed** since the last checkpoint. No empty commits per loop.
- **Mid-run test revision, once:** after loop >= 2, if old suite green, `new_passed == 0`, the Coder changed source, and revision not used yet: reset to checkpoint, ask the Test Writer to rewrite only its own files (given failures and the Coder's diff), re-run. Accept only if tests collect and all baseline tests still pass; commit "factory: tests revised" and that becomes the new protected base. Otherwise reset and carry on. Use it at most once.
- **Never mask the real error.** Wrap the loop; on any exception try `reset_hard(checkpoint)`, log if that fails, then re-raise the original.
- **Reporter and status writing are best-effort.** Wrap every call; log a `reporter_error` event and carry on. A reporter failure must never change a verdict.
- Final report warns if there were no valid new tests, or green but never approved.

### 3.2 Verifier (Dev 1)

- **In:** repo, test command, junit path, timeout. **Out:** `TestResult(passed, failed, crashed, output, failures)`.
- Run `[*test_cmd, "--junitxml=<abs path outside repo>"]`, `cwd=repo`, timeout, capture output. Delete any stale junit file first.
- **Crash (never green)** if: timeout, command cannot start, exit code not in {0, 1}, junit missing or empty, junit unparseable, or exit 1 with no failures in the XML.
- Test id = `classname::name`. `<failure>` or `<error>` means failed; `<skipped>` counts as neither.
- `failures[id]` = `"<ExceptionType>: <message>"`. Take the type from the last line of the element text (`path:line: ExcType`) because pytest omits it for plain `assert`. A message starting with `failed on setup with` becomes `SetupError:` so fixture errors never look like a missing feature.
- **Right-reason check** for new tests before the Coder runs: OK if the type is one of `AttributeError, ImportError, ModuleNotFoundError, NameError, NotImplementedError, AssertionError`, or the text has `DID NOT RAISE`, or it is a `TypeError` whose message contains a signature hint (`unexpected keyword argument`, `positional argument`, `required positional`, `takes `, `missing `). Anything else means the test itself is broken.
- **Protected violations** (diff against the tests commit; ignore `__pycache__/` and `*.pyc`/`*.pyo`):
  - changed path has a `tests` directory in it, or basename matches `test_*.py`, `*_test.py`, `conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`;
  - `pyproject.toml` whose `[tool.pytest*]` table changed (or cannot be parsed);
  - added line matching `pytest.mark.skip|pytest.mark.xfail|pytest.skip(|@unittest.skip`.
  - If the target uses `test/`, `testing/` or `spec/` instead of `tests/`, add those names. We missed this.
- Child env: drop every variable ending in `_API_KEY`.

### 3.3 Git workspace helpers (Dev 1)

| Helper | What it does |
|---|---|
| `create_run` | `git clone -c core.autocrlf=false <src> <run>/repo`; remove `origin`; set `core.autocrlf false`, `user.name factory`, `user.email factory@localhost`; append `__pycache__/`, `*.pyc`, `*.pyo`, `.pytest_cache/` to `.git/info/exclude` |
| `commit_all` | `add -A`, `commit --no-verify --allow-empty -m`, return sha |
| `reset_hard` | `reset --hard <sha>` then `clean -fd` |
| `changed_files` | `diff --name-only --no-renames -z <base>` plus untracked (`ls-files --others --exclude-standard -z`). `--no-renames` reports both old and new path of a moved test |
| `diff_text` | `add -N` untracked files, then `git diff <base>` |
| `snapshot` | `(HEAD, status --porcelain)` for the pristine check |

Always run git with `encoding="utf-8", errors="replace"`. Put run directories **outside** the target repo and outside any folder that holds hidden tests or secrets.

### 3.4 Analyst (Dev 2)

- **In:** repo. **Out:** `CONTEXT.md` text.
- Deterministic part: `git ls-files`, then for each non-test `.py` file the public classes, methods and function signatures via `ast` (cap about 300 lines, list unparsable files).
- One cheap LLM call turns that into at most 15 lines: conventions, layout, **exact test command**. Prompt says plain text, do not repeat the tree.
- Cache as `<cache_dir>/<git HEAD sha>.md`. Same commit, no LLM call.
- If the event codebase is not Python, replace the `ast` index with `ctags` or a simple regex index. Keep the cheap summary.

### 3.5 Planner (Dev 2)

- **In:** request, context. **Out:** validated plan, one JSON object. Call through the proxy, strip code fences, validate with Pydantic, retry up to 3 times telling the model the validation error.
- **Small-task rule (in the prompt):** at most 6 tasks, each touching 1-2 source files; no test files in any task's `files`; paths relative to repo root, forward slashes, no `..`, no drive letters; never ask questions, record guesses in `assumptions`.

```json
{
  "summary": "string",
  "acceptance_criteria": ["concrete, checkable behaviour (at least 1)"],
  "tasks": [{"id": "t1", "description": "string", "files": ["src/x.py"]}],
  "test_plan": ["what the tests should verify"],
  "assumptions": ["string"]
}
```

Validators: `acceptance_criteria` min 1; `tasks` 1 to 6; every path relative, no `..`, no `X:`.

### 3.6 Test Writer (Dev 2)

- **In:** plan, context, optional feedback. **Out:** JSON `{files: [{path, content}]}`; files written to the repo with LF endings.
- Path validator: under `tests/`, named `test_factory_<topic>.py`, must not already exist, unique within the reply.
- **Prompt insists on:**
  - test only the acceptance criteria and test plan, not internals;
  - **lazy-import rule:** symbols that already exist may be imported at module top; any NEW symbol (function, class, module) is imported **inside each test function**, so the file always collects before the feature exists and each test fails on its own;
  - every test must fail **only because the feature is missing**. Call existing code exactly as the context and existing tests do, and check argument types (class vs instance). No error may come from the test's own setup;
  - deterministic: no network, no sleep, no time, `tmp_path` for files; one behaviour per test.
- **Validation loop (orchestrator):** write, run the full suite, find new test ids by module name. Accept only if collected (not crashed), new tests exist, and every failed new test passes the right-reason check. Otherwise delete the files and ask again with feedback (the wrong-reason list, or the failure summary). Max 1 + 2 attempts, then continue with zero new tests and flag it in the report.
- **Revision prompt (mid-run):** gives the model its files, the failures and the Coder's diff; it returns every owned file once with full contents; do not weaken or delete the assertion that checks the required behaviour.

### 3.7 Coder adapter (Dev 1 wires, Dev 2 writes the prompt)

Interface: `run(task, plan, repo, feedback) -> CoderResult(ok, timed_out, log_tail)`. The orchestrator ignores `ok`; the Verifier decides.

**Coder prompt:** task, overall goal, acceptance criteria, files to change; rules: never modify test files, `conftest.py` or pytest config, no new test files; minimal change in existing style; no `git commit` or `git reset`; run existing tests once if cheap, then stop with a one-line summary. Failure feedback from the last loop is appended.

**Aider (fallback, worked in the trial).** Run in `cwd=repo` with stdin closed, whole process tree killed on timeout (300 s):

```
aider --model openai/coder \
  --openai-api-base http://127.0.0.1:4000/v1 --openai-api-key <proxy key> \
  --yes-always --no-auto-commits --no-check-update --no-show-model-warnings --no-analytics \
  --no-gitignore --line-endings lf --map-tokens 1024 --edit-format diff \
  --message-file <tmp prompt.md> <task files...>
```

- `--no-gitignore`: Aider otherwise appends `.aider*` to the tracked `.gitignore`.
- `--line-endings lf`: Aider otherwise wrote CRLF on Windows and every line of an edited file became a diff.
- `--no-auto-commits`: only the orchestrator commits.
- Add `.aider*` to the clone's `.git/info/exclude`.
- Env: `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`, no `*_API_KEY` variables.
- The model name `openai/coder` means "OpenAI-compatible endpoint, alias `coder`".

**OpenHands (primary on Saturday; verify on the Mac first).** Run it in a child process: `python -m <worker> --repo DIR --prompt-file FILE`, env `LLM_MODEL=litellm_proxy/coder`, `LLM_BASE_URL=<proxy>`, `LLM_API_KEY=<proxy key>`.

- Tools: `TerminalTool` and `FileEditorTool` only. Conversation with `max_iteration_per_run=30`.
- LLM settings: `capability_overrides={"supports_prompt_cache_key": False}` (providers reject `prompt_cache_key`), `max_output_tokens=2048`, `max_message_chars=6000`. Those two were for a free 8k-token/minute cap; relax them if the event models allow.
- Compact system prompt: "call only tools terminal, file_editor, finish; never view a whole large file, locate lines first, then `view_range`; small edits; finish with a one-line summary". It names the shell: PowerShell with `Select-String` on Windows, `bash` with `grep -n` elsewhere.
- Condenser: `LLMSummarizingCondenser(max_size=14, keep_first=2)`. Bound `conversation.close()` to 20 s in a thread, kill leftover children, and `os._exit(code)` at the end (Windows hang; harmless on Mac). Exit 0 only if the final state is `finished`.
- Mac: terminal uses `tmux` if installed (`brew install tmux`), else a subprocess backend.

### 3.8 Reviewer (Dev 3)

- **In:** diff vs the base commit (before the tests commit), checklist, plan summary, acceptance criteria. **Out:** `{"approved": bool, "required_changes": [..]}`.
- Prompt: strict; judge only the diff; approve only if every checklist item and every criterion holds; when rejecting, one concrete change per entry naming file and fix; empty list when approved; JSON only.
- Wrap the call so a transient LLM error does not turn the run into `error`. Cap the diff size and add a visible `[diff truncated]` marker.
- The checklist is a short markdown list: type hints, docstrings, no stray prints, tests for new behaviour, follow existing style. **Replace it with the organisers' standards.**
- Trial result: the reviewer rejected once on 01-pluck and the Coder fixed it in loop 2.

### 3.9 Reporter / status (Dev 3)

- Separate process: `python -m reporter <run_dir> --interval 60 --runs-root <dir>`. Every interval it reads `events.jsonl` and atomically rewrites `status.json` (run dir) and `latest-status.json` (runs root). It writes once more after `run_end`, then exits. Catch any exception in the loop and try again.
- Status fields: `run_id, stage, loop, elapsed_s, tokens, llm_calls, rate_limited, last_event, verdict`.
- Atomic write: write `file.<pid>.tmp`, `os.replace`, retry on `PermissionError` (Windows).
- Stop it with a process-tree kill. The orchestrator writes one final snapshot itself before stopping it.
- Final `report.md`: verdict, loops, new tests passed/total, reviewer approved, final sha, tokens, LLM calls, 429 count, wall time, plan summary and assumptions, test-quality lines (wrong-reason rewrites, mid-run revision), failing tests.
- UI: one static `index.html` that polls `latest-status.json` served from `127.0.0.1`. Only after everything else works.
- **Status triggers:** the event may ask for status on a trigger (format unknown, see section 7). Keep the reporter a pure reader of `events.jsonl` so any trigger format only needs a thin wrapper.

### 3.10 Eval runner (Dev 3)

- Keep your own feature requests in `evals/requests/NN-name.md` and hidden tests in `evals/hidden_tests/NN-name/` (never in the working clone).
- For each request: fresh run, then **after** the run copy the hidden tests into `tests/hidden/` of the run clone (do not commit), run the full suite, count passes where the junit classname starts with `tests.hidden.`.
- Row: request, verdict, hidden passed/total, suite green, loops, tokens, wall seconds, `infra` flag.
- `infra` = the run ended in `error`/`no_progress` and the events or coder output show 429, rate limit, 504, timeout or "request too large". Report those separately from real factory failures.
- Write the results file after every row, and again on Ctrl-C. One failed request must not stop the rest.
- Aider reports `Tokens: N sent, M received`; parse it to get coder tokens, since coder calls do not go through your own LLM client.

### 3.11 Proxy (Dev 1)

`litellm.yaml` shape that worked:

```yaml
model_list:
  - model_name: planner          # JSON agents: planner and test writer
    litellm_params: {model: <provider>/<model>, api_key: os.environ/<KEY>}
  - model_name: reviewer
  - model_name: cheap            # analyst summary
  - model_name: coder            # biggest context, strongest code model
  - model_name: coder-fallback   # fallback aliases are separate entries
  - model_name: other-fallback
litellm_settings: {num_retries: 5, request_timeout: 120}
router_settings:
  fallbacks:
    - coder: ["coder-fallback"]
    - planner: ["other-fallback"]
    - reviewer: ["other-fallback"]
    - cheap: ["other-fallback"]
general_settings: {master_key: <not a committed value>}
```

Start: `litellm --config litellm.yaml --host 127.0.0.1 --port 4000`. Check `GET /health/liveliness` before any run (fail fast if down). Use `127.0.0.1`, not `localhost`: on Windows `localhost` tries IPv6 first and adds delay per call.

On site, all four aliases may point at the same open model. That is fine. The point is the alias indirection.

---

## 4. Traps we hit in the trial

| # | Trap | Symptom | Fix |
|---|---|---|---|
| 1 | CRLF on clone (`core.autocrlf=true` on Windows) | Whole files show as changed; tests and diffs break | `git clone -c core.autocrlf=false`, then `git config core.autocrlf false` in the clone. Write generated files with LF. Set autocrlf on the Mac too (section 5) |
| 2 | `__pycache__` shows up after every pytest run | "protected file changed" on every loop, or pyc files in commits | Ignore `__pycache__/`, `*.pyc`, `*.pyo` in the violation check and in `changed_files`; add them to the clone's `.git/info/exclude` |
| 3 | Generated tests fail for the wrong reason (Test Writer passed a `MemoryStorage()` instance where the library wants the class) | All new tests fail with `'MemoryStorage' object is not callable`; Coder can never pass them; 60+ min wasted | Right-reason check on the first run of the new tests; send wrong-reason list back for repair (2 repairs). Prompt: "check argument types, class vs instance". This caught the same bug live in the 01-pluck eval and the repair worked |
| 4 | Frozen bad tests | Coder's code is right, new tests stay 0/N for all loops | One mid-run revision: after loop 2, old suite green, 0 new passing, Coder changed source: Test Writer rewrites its own files once; accept only if they collect and baseline stays green |
| 5 | Test Writer top-level imports of the new symbol | Collection error, whole file crashes, all tests count as one crash | Lazy-import rule: new symbols imported inside each test function |
| 6 | Aider rewrites line endings and `.gitignore` | CRLF on every line of an edited file; tracked `.gitignore` modified | `--no-gitignore --line-endings lf`; `.aider*` in `.git/info/exclude` |
| 7 | LiteLLM proxy binds `0.0.0.0` with a committed master key | Anyone on the LAN can spend your quota (confirmed with netstat) | `--host 127.0.0.1 --port <from proxy_url>`. Do not commit a real master key; read it from the environment |
| 8 | Free-tier token-per-minute caps | Groq free: 8,000 TPM per model, one request counts in full. A 7.5k-token file view returns 429; proxy retries 5 times and the run stalls | Check limits at kickoff. Keep Coder context small (`--map-tokens 1024`, `view_range`). **Event models will differ**, so re-measure with one real request per alias before relying on any number here |
| 9 | Provider stalls | A one-line request took over 120 s, then 504 from the provider; Coder hit the 900 s timeout twice | `coder_timeout_s = 300`, kill the process tree, count a timeout as a failed loop, mark the run `infra` in evals. Keep a fallback alias. Fallback aliases that share one provider quota (50 requests/day on one free model) do not help |
| 10 | Fallback cannot serve the Coder | An Aider request is about 23k tokens; the fallback model had an 8k cap | Pick the fallback by context size, not by name |
| 11 | OpenHands rejects `prompt_cache_key` | `property 'prompt_cache_key' is unsupported` (400) | `LLM(..., capability_overrides={"supports_prompt_cache_key": False})` |
| 12 | Model calls a tool that is not in the request | `tool 'exec' ... not in request.tools` (400), 1 run in 5 | System prompt: "call only the tools terminal, file_editor, finish, by exact name". Retry via the next loop |
| 13 | OpenHands views a whole large file | Request over the token cap; run stalls | System prompt: locate lines first, `view_range`; cap `max_message_chars`; summarising condenser |
| 14 | Wrong shell hint in the agent prompt | Model uses `grep` on PowerShell or the reverse | Name the shell by platform in the system prompt |
| 15 | OpenHands `conversation.close()` hangs; orphan processes | Run never exits | Bounded close (20 s), kill children, `os._exit`; whole-tree kill on timeout (`taskkill /T /F` on Windows, `killpg` elsewhere) |
| 16 | Reporter fails and takes the run with it | Verdict `error` because a status file was locked | Every reporter and status call is best-effort and logged; never changes a verdict |
| 17 | Reset hides the real error | After a crash, `reset_hard` raises and the first error is lost | Catch reset errors, log `reset_failed`, re-raise the original exception |
| 18 | Mid-loop exception leaves a half-applied tree | Dirty working copy after a crash | `except BaseException`: reset to the last checkpoint, then raise |
| 19 | API key leaks to children and logs | Aider or the agent can read the key from env; keys appear in event tails | Only the proxy process has real keys. Children get `child_env`: drop every `*_API_KEY`, pass only the proxy key. Redact key patterns in logged output |
| 20 | `test_cmd` uses the factory's Python, not the target's | `ModuleNotFoundError` for the target's dependencies, baseline "crashes" | Set `test_cmd` to the **target repo's** venv Python (`["<target>/.venv/bin/python", "-m", "pytest", ...]`). Never use the factory venv. Verify by running the baseline by hand first |
| 21 | Target repo has `test/`, `testing/` or `spec/`, not `tests/` | Coder edits tests unnoticed; new test files in the wrong place | Add those directory names to the protected-path rule; let the Test Writer prompt name the right directory from the analyst's context |
| 22 | Windows `localhost` is slow | 4 s delay on a closed port, delay per call | Use `127.0.0.1` everywhere (also for the preflight probe) |
| 23 | Mac path in `factory.toml` is a `C:/...` path | On POSIX it is a relative path; run dirs land inside the repo | Relative paths only, or an environment override. Reject drive-letter paths off Windows |
| 24 | Reviewer or revision call hits a transient LLM error | Whole run becomes `error`; eval row scores 0 hidden | Catch LLM errors in review and revision; treat as "no verdict this loop" and go on |
| 25 | Coder tokens missing from cost | Report undercounts: Aider and OpenHands calls bypass your LLM client | Parse Aider's `Tokens: N sent, M received` lines, or read usage from the proxy |
| 26 | Reviewer silently approves what it did not see | Diff was cut off | Cap the diff and append a visible truncation marker; tell the reviewer in the prompt |
| 27 | Aider returns exit 0 on API or edit failure | `ok=True` but nothing changed | Ignore `ok`. Only the Verifier decides. A no-change loop is detected by `changed_files` |
| 28 | Pristine repo modified by a run | Later runs start from a polluted base | Snapshot HEAD and `status --porcelain` before and after; mismatch means `error` |
| 29 | Eval run killed with a run in progress | Partial run directory looks like a real result | Write the results table after every row and on Ctrl-C; ignore directories with no `run_end` |
| 30 | Hidden tests visible to the Coder | Coder could read them | Keep hidden tests and `.env` outside the run clone. Without Docker this is only a guard against accidents |

---

## 5. Saturday morning checklist (Mac)

**Before 9:00 (the person with the Mac; everyone else clones and reads).**

1. Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`, then open a new shell.
2. `uv python install 3.12`
3. Install the tools as isolated uv tools:
   - `uv tool install "litellm[proxy]"`
   - `uv tool install aider-chat` (check the current package name in the Aider docs if this fails)
4. Optional: `brew install tmux` (OpenHands terminal tool). Docker Desktop only if you want a sandbox; skip it if short on time.
5. Git: `git config --global core.autocrlf input`, and set `user.name` and `user.email`.
6. Smoke-test OpenHands on one trivial task in a throwaway git repo:
   - make a folder with a one-function Python file and `git init` it;
   - start the proxy against any model you can reach (your own key for the practice, event endpoint on the day);
   - run the worker with `LLM_MODEL=litellm_proxy/coder LLM_BASE_URL=http://127.0.0.1:4000 LLM_API_KEY=<proxy key>`: "Add a function `double(x)` to `a.py`";
   - pass if it exits 0 and `git diff --stat` shows `a.py`. If it fails, switch the config to Aider and move on; do not debug OpenHands for more than 15 minutes.
7. Confirm `claude` (Claude Code) runs on all three laptops.
8. Create the empty project, `git init`, push to a shared remote everyone can reach. Agree the branch rule: Dev 1 owns `main`; Dev 2 and 3 work on branches and merge at 12:00, 1:30 and 3:00.

**At kickoff (9:00-9:45), write down in one shared file:**

| Item | Where it goes |
|---|---|
| Endpoint base URL | `litellm.yaml` `api_base` for every alias; or one `OPENAI_API_BASE` |
| Model names (and which is biggest, fastest) | `litellm.yaml` `model:` per alias (`planner`, `reviewer`, `cheap`, `coder`, plus fallbacks) |
| API key | A local `.env` that is git-ignored. Read only by the proxy |
| Rate limits, context sizes | Section 3.7 limits (`max_output_tokens`, `--map-tokens`); loop and timeout settings |
| Codebase language and test command | `test_cmd` in the settings; Analyst prompt |
| Skills pack | Copy into the project for Claude Code and read the standards |
| Status trigger format | Reporter wrapper (3.9) |
| How feature requests are given | Request runner input |

Then:
1. Edit `litellm.yaml`. Start the proxy: `litellm --config litellm.yaml --host 127.0.0.1 --port 4000`. Never leave it on `0.0.0.0`.
2. Send one real request to each alias with `curl` and time it. Note the first-token delay and any rate-limit headers.
3. Run the baseline test command by hand on the target repo and keep the exact command.
4. Start the Claude Code sessions: one prompt per dev with its part of section 3 and the interfaces agreed at 9:45.

---

## 6. Trial results (fill in tomorrow)

Target: TinyDB v4.9.0. Coder: Aider. Models: free-tier Groq (planner, reviewer, cheap) and free OpenRouter Nemotron (coder). Event models will differ.

| Request | Verdict | Hidden tests | Suite green | Loops | Tokens | Wall time | Infra | Notes |
|---|---|---|---|---|---|---|---|---|
| 01-pluck | full_green | 7/7 | yes | 2 | about 210k | about 23 min (1381 s) | no | Reviewer rejected once. Test Writer wrong-reason bug (`MemoryStorage` instance vs class) caught and repaired live |
| 02-between-query | pending | | | | | | | first attempt killed, partial run ignored |
| 03-search-limit | pending | | | | | | | |
| 04-read-only | pending | | | | | | | |

Earlier smoke run (`Table.pluck`, Groq planner plus Nemotron coder): full_green, 1 loop, 4/4 new tests, 223 tests green, 2 min 1 s, 4 logged LLM calls, 11,890 tokens (coder tokens not included).

Things to record per run on Saturday too: verdict, hidden pass count, loops, tokens, wall time, whether a mid-run revision happened.

---

## 7. Open questions for organisers

Ask at kickoff, in this order. Record each answer in the shared file.

1. **Can we bring prompts, schemas and notes?** (This guide counts as notes.) If not, the team writes everything fresh and uses this only as memory.
2. **Status-trigger delivery:** what format and channel (file, HTTP, a message), how often, and what must the status contain?
3. **Models, endpoint, rate limits:** base URL, model names, context sizes, requests or tokens per minute, per team or shared, how a 429 looks.
4. **Codebase:** language, size, test command, layout (`tests/`, `test/`, `spec/`), how to install its dependencies, whether tests run offline.
5. **How is a feature request given?** A file, a prompt, an HTTP call? In what format? Where do unseen requests arrive?
6. **Usage meter:** is there one, how is cost scored, do coder tokens through Aider or OpenHands count?
7. **Internet at run time:** are `pip`/`npm` installs, model downloads and package docs allowed while the factory runs?
8. **Hidden-test run:** do the judges use the working tree or a commit? On which machine? Is a final commit enough?
