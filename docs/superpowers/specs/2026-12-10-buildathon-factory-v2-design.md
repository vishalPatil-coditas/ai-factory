# Buildathon factory v2: any language, problem-to-features, control screen

Date: 2026-12-10. Status: draft for approval.
Builds on: `2026-12-09-trial-software-factory-design.md` (the trial) and `docs/SATURDAY-BUILD-GUIDE.md`.

## 1. Intent and why

The organisers now let teams build their software factory before the event (Buildathon by AIFwd, Saturday 12 Dec 2026, Coditas Nyati office). On the day: the morning is for fixing and testing the factory; in the afternoon the problem is revealed, the factory works alone on **one codebase**, and at the end the organisers run **hidden tests** against what it built. This repo, until now a throwaway trial, becomes the factory we take in.

Every decision here is aimed at the judging list, in the organisers' order of weight:

1. **The feature works**: hidden tests pass, nothing built earlier breaks (counts most, by far).
2. Coditas standards: their rules and full build process.
3. Runs alone: nobody touches the code.
4. Agent team: clear jobs, clear handoffs.
5. Checks itself: how it tests and reviews its own work.
6. Knows the code: understands the codebase.
7. Cost and time: tokens and minutes.
8. Control screen: how we run and watch it.

Event rules that constrain the design: at run time only free or open models (no Claude); after the reveal nobody edits code, but we **may watch, restart and answer the factory's questions**; every run must leave commits, logs and cost. Every few minutes the factory must write a status report in a fixed shape (slide 20, marked "Draft"):

```
# status · team agent-grid · 14:45
task:      3 of 7 · cleaning costs
station:   test
tests:     14 of 16 passing
commits:   23 so far
cost:      $0.84 so far
stuck on:  nothing
```

We do not know the codebase's language or the shape of the problem. The status example ("task 3 of 7") suggests one problem statement holding several features.

## 2. Goals, non-goals, anti-goals

Goals (in priority order; items 1-4 were agreed, 5 only if time is left):

1. **Language-agnostic.** Works on a repo in any common stack, not just Python/pytest.
2. **Control screen.** A Coditas-branded local web page: paste the problem statement and a repo URL (or path), start, watch, answer questions, stop, restart. The factory writes the slide-20 status report itself.
3. **Problem to features.** A new Manager agent splits the problem into an ordered list of features. Each feature goes through the full pipeline (tests, code, verify, review, commit) on top of the previous one. Finished features' tests become protected.
4. **Quick wins for judging points 2 and 5:** secrets scan, repo/organiser rules fed to the agents, a test hold-out the Coder cannot see, a cap on Reviewer rejections.
5. (Optional) Browser checks (Playwright: phone and desktop screenshots, basic accessibility). Not designed here.

Non-goals: multi-repo problems; running several runs at once; authentication on the control screen (it binds to 127.0.0.1); deploy or production monitoring; paid models; rewriting the trial's core loop beyond what these goals need.

Anti-goals (a failure even if it technically works):

- The Python/TinyDB path gets worse. The trial's 29/29 on the 4 TinyDB evals is the regression bar.
- An LLM decides green. The Verifier (a script reading JUnit XML) stays the only judge.
- A failing feature takes down the features already done. Earlier green work must always survive.
- The factory stalls silently. If it is stuck, the status report and the screen say so.
- The factory waits forever on a human. Questions time out and it carries on with stated assumptions.

## 3. Constraints

- Free models only, via the existing LiteLLM proxy (`litellm.yaml`, aliases `planner`, `reviewer`, `cheap`, `coder`). Known limits: Groq 8k TPM; OpenRouter free 20 rpm and 50 requests/day (resets 05:30 IST). The organisers will share more free sources; adding them is a `litellm.yaml` edit, out of scope here. More features per problem means more calls, so every new LLM call must earn its place.
- Saturday host: a teammate's M4 Mac (primary). Development host: Windows 11. Both must work. Python 3.12, `uv`.
- Toolchains available on the dev laptop: Python, Node 24 / npm 11, Java 24. Not installed: Go, .NET, Rust. Only Python and Node can be proven end to end before Saturday.
- Time: about 48 hours of building, then Saturday morning for fixes.
- The existing 238 tests stay green; the trial's design rules (deterministic orchestrator, checkpoint and revert, protected tests, best-effort non-Verifier parts) stay.

## 4. Approaches considered and chosen

**Problem shape.** (a) One request per run, as in the trial: simpler, but 7 features squeezed into one plan and one test batch mostly fail together. (b) Split into features, full pipeline per feature, in order: partial credit survives a failing feature and the "task i of n" status falls out naturally; costs more model calls. **Chosen: (b).**

**Learning a new stack's commands.** (A) Built-in stack profiles detected from marker files: predictable, but only covers stacks we write. (B) The model writes the profile from the repo: covers anything, unreliable on free models. (C) A first, B as fallback, accepted only if the existing tests then run and produce a parseable JUnit report; a human override from the control screen always wins. **Chosen: (C).**

**Control screen technology.** (A) Extend the existing stdlib `http.server` UI: plain HTML/CSS/JS, polling, no new dependencies, already tested on Windows. (B) FastAPI with server-sent events: smoother, more dependencies and moving parts, for the lowest-weighted judging point. (C) Streamlit/Gradio: fastest to build, hard to brand, awkward for long restartable runs. **Chosen: (A).**

Calls made by Claude and accepted by the user (2026-12-10): questions only at the start, with a timeout; a per-feature test hold-out; restart resumes from the first unfinished feature; push to the repo URL is a toggle, off by default; standards files found in the target repo are fed to the agents; secrets scan before each feature commit; the status report comes from a template file.

## 5. Design

### 5.1 Flow

```
problem statement (screen or --problem file)  +  repo (URL or local path, optional ref)
   |
 Intake: clone URL into workspace/<slug> (pristine copy), or use the local path
   |
 Run copy (as today: git clone into runs_root/<run_id>/repo, origin removed)
   |
 Stack: detect profile -> (fallback) LLM-proposed profile -> install deps -> baseline test run
   |      baseline unusable -> ask on screen (test command) -> else stop "stack_unknown"
   |
 [Analyst]  file tree + symbol index + rules files + one cheap summary -> CONTEXT.md
   |
 [Manager]  problem -> features (<= 8, ordered) + questions + assumptions   (NEW)
   |
 questions window: blocking questions wait up to question_timeout_s for answers on screen
   |
 for each feature i of n (in order, each on top of the last green commit):
   |   [Planner]      feature -> plan (<= 6 tasks)                          (as today)
   |   [Test Writer]  visible tests + hold-out tests, right-reason checked  (extended)
   |   fix loop:      [Coder] each task -> protected check -> [Verifier] visible tests
   |                  -> checkpoint or revert                               (as today)
   |                  visible all green -> hold-out check -> secrets scan -> [Reviewer] (capped)
   |   feature done: commit hold-out tests, commit "factory: feature i/n done", optional push
   |   feature failed: reset to the feature's last green checkpoint, mark failed, go on
   |
 retry pass: failed features once more if budget remains
   |
 final report.md + final status.md     [Reporter] writes status.json + status.md every N s
```

The trial's per-request pipeline (`_execute` in `factory/orchestrator.py`) becomes the per-feature step. Its context, baseline and plan stages split: context and stack happen once per run; baseline, plan, tests and fix loop happen once per feature.

### 5.2 Stack profiles (goal 1)

A `StackProfile` (pydantic model, new module `factory/stacks.py`) holds everything the trial hard-codes for pytest:

| Field | Purpose | Python/pytest example |
|---|---|---|
| `name` | shown in status and report | `python-pytest` |
| `detect` | marker files at repo root (first match wins, in a fixed priority order) | `pyproject.toml`, `setup.py`, `pytest.ini` |
| `install_cmd` | run once in the run copy before baseline; may be empty | `[]` (uses the factory's interpreter; see 5.2.4) |
| `test_cmd` | argv; `{junit}` is replaced by the report path, `{python}` by the interpreter | `["{python}","-m","pytest","-q","-p","no:cacheprovider","--junitxml={junit}"]` |
| `test_env` | extra env for the test command (some reporters take the output path from env) | `{}` |
| `ok_exit_codes` | exit codes meaning "tests ran" (anything else is a crash) | `[0, 1]` |
| `empty_exit_codes` | exit codes meaning "no tests found" (baseline of a repo without tests) | `[5]` |
| `test_globs` | what counts as a test file (protected, and the Test Writer's naming) | `test_*.py`, `*_test.py`, `tests/**` |
| `protected_files` | runner config the Coder may not touch | `conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, pytest table in `pyproject.toml` |
| `new_test_path` | template for factory test files | `tests/test_factory_{slug}.py` |
| `skip_pattern` | regex for added skip/disable markers | today's `_SKIP_PATTERN` |
| `right_reason` | regexes on a failure's detail meaning "feature missing", not "test broken" | today's exception names and signature hints |
| `source_exts` | files the Analyst indexes for symbols | `.py` |
| `lint_cmd` | optional | `[]` |

Built-in profiles: `python-pytest`, `node-jest`, `node-vitest`, `node-mocha` (only if cheap), `java-maven`, `java-gradle`, `go`, `dotnet`, `rust-cargo`, `ruby-rspec`. Commands and reporter flags come from `docs/SATURDAY-BUILD-GUIDE.md` section 3.12, which were checked against each runner's docs. `python-pytest` and the Node profiles are proven end to end before Saturday; Java gets a smoke test if time allows; the rest are unit-tested (detection and JUnit parsing from sample reports) and labelled "unproven" in the guide.

Node profiles pick the runner from `package.json` (`devDependencies`, `scripts.test`). Reporters that are not in the repo (e.g. `jest-junit`) are installed into the run copy only, with `npm install --no-save`, so they never appear in the diff.

#### 5.2.1 Detection and fallback

1. If the run has an explicit override (screen field or `--stack` / `--test-cmd`), use it.
2. Else detect from marker files. Several matches (a monorepo, or Python tooling in a JS repo): prefer the one whose marker sits at the repo root and whose test command finds tests; the report records the choice.
3. Else ask the `planner` model for a profile (JSON, same schema), given the file list and the content of the manifest files.
4. Accept a profile only if `install_cmd` succeeds and the baseline test run produces a parseable JUnit report (or a "no tests" exit code). A model-proposed profile that fails this check is retried once with the error as feedback.
5. Still nothing: post a blocking question on the screen ("What command runs the tests, with JUnit output?"), wait `question_timeout_s`, then stop with verdict `stack_unknown`.

#### 5.2.2 Identifying new tests without language knowledge

The trial maps test file paths to JUnit `classname` (a Python-only rule). v2 uses a set difference instead: **new tests = test ids in the run after the Test Writer's files are added, minus the test ids in that feature's baseline.** Test ids stay `classname::name` from the JUnit `<testcase>` element (some runners also set `file`; include it when present). This works for every runner that emits stable ids, and is how hold-out tests are identified too.

#### 5.2.3 Baseline that is not all green

The trial stops with `baseline_red` if any existing test fails. A real codebase may ship with a few failing tests, which would kill the whole afternoon. v2: failing baseline tests are recorded as **known failing**, excluded from "must still pass" and from green, and listed in the report. Only a crashed or unparseable baseline stops the run (after the fallback in 5.2.1).

#### 5.2.4 Install

`install_cmd` runs once per run in the run copy (e.g. `npm ci` when a lockfile exists, else `npm install`; `mvn -q -DskipTests install`). For Python, the trial ran tests with the factory's own interpreter; v2 keeps that as the default and, if the target repo has its own `pyproject.toml` dependencies, installs them into a per-run venv with `uv` (builder's call on the exact mechanism, keeping TinyDB working). If the Coder changes a dependency manifest, the install command runs again before verifying.

#### 5.2.5 Stacks where a missing symbol breaks the build (Claude's call)

In Go, Java, C#, Rust and type-checked TypeScript, a test that references a symbol that does not exist yet stops the build: the runner produces no `<testcase>` entries, often no XML at all. The set-difference rule (5.2.2) then finds zero new tests. v2 handles this explicitly instead of letting it fall into `no_valid_tests`:

- Each profile has `compile_error` regexes (e.g. `cannot find symbol`, `undefined:`, `error TS2305|TS2307|TS2339|TS2304`, `error\[E0425\]|error\[E0433\]`, `CS0103|CS0246`) and a `test_decl` regex that counts test cases in a source file (`@Test`, `func Test\w+\(`, `\b(it|test)\(`, `#\[test\]`, `\[Fact\]|\[Test\]`).
- After the Test Writer: if the run crashes, and every compile error in the output points at the new test files and matches `compile_error`, the tests are "red for the right reason". `new_total` is then counted statically with `test_decl` over the new files.
- During the loop a crash is red, as today. A Coder loop that still does not compile is reverted, and the compiler errors go back as feedback (they name exactly what is missing, so the next loop can add all of it). `new_passed` is 0 until it compiles. Once it compiles, `new_total` switches to the set-difference count.
- Hold-out file that does not compile: feedback is `"hidden checks do not compile: missing <symbol names>"`, taken from the compiler errors, never the test code.
- Node: Vitest and Babel-based Jest strip types, so a missing export fails at run time (`is not a function`, `Cannot find module`) and the normal rule works. `ts-jest` needs `reportTestSuiteErrors=true` in the `jest-junit` settings so suite errors appear in the report. The Node practice repo must use TypeScript or `ts-jest` for one of its two requests, so this path is proven, not assumed.

#### 5.2.6 Analyst symbol index

Python keeps the `ast` index. Other languages get a light regex extractor per profile (functions, classes, exported names), capped at the same 300 lines. The file tree and the cheap LLM summary already work for any language.

### 5.3 Manager agent (goal 3)

New agent `factory/agents/manager.py`, model alias `planner`, prompt `prompts/manager.md`. Input: problem statement, CONTEXT.md, rules (5.6). Output (validated JSON, same retry mechanism as the Planner):

```json
{
  "summary": "...",
  "features": [
    {"id": "f1", "title": "short title for the status line", "description": "...",
     "acceptance_criteria": ["..."], "depends_on": []}
  ],
  "questions": [
    {"id": "q1", "question": "...", "default_assumption": "...", "blocking": true}
  ],
  "assumptions": ["..."]
}
```

Rules: 1 to 8 features, ordered so each builds on the previous ones; a problem that is really one feature gives one feature (so the trial's single requests still work). Each feature's text sent to the Planner is the feature plus the problem summary, the assumptions and any answers.

### 5.4 Questions (goal 2, "answer its questions")

- Only the Manager asks, once, at the start. Questions go to `run_dir/questions.json`.
- If any question is `blocking`, the run waits up to `question_timeout_s` (default 300) for answers posted from the screen to `run_dir/answers.json`. Non-blocking questions do not wait. Unanswered questions use their `default_assumption`, and the report says so.
- While waiting, status shows `stuck on: waiting for answers (q1, q2), 3m left`.
- The stack fallback (5.2.1 step 5) uses the same mechanism.
- CLI runs: `--no-questions` skips the wait (defaults used). Eval runs always skip it.

### 5.5 Feature loop and commits (goal 3)

Per feature, on the run repo, starting from the last green commit:

- **Baseline** = the test run at the feature's start. It includes earlier features' tests, so they must keep passing (the trial's "pre-existing tests must still pass" rule now protects earlier features for free).
- **Protected files** = every file matching the profile's `test_globs` / `protected_files` that exists at the feature's start, plus skip markers added anywhere, plus the hold-out rule below. The Test Writer's new files for the current feature are protected from the Coder as in the trial.
- **Commits** (prefix `factory:`, author `factory`): `f3/7 tests: <title>`, `f3/7 green after loop 2`, `f3/7 hold-out tests`, `f3/7 done: <title>`. The trail shows exactly which feature each commit belongs to.
- **Budgets**: `run_budget_s` for the whole run (default 3 h; the afternoon length is unknown, set it on the day) and `feature_budget_s` per feature (default 40 min, the trial's run budget). A feature stops at whichever ends first.
- **Feature outcome**: `done` (green incl. hold-out, reviewed or review capped), `partial` (some progress committed, not all green), `failed` (no progress; reset to the feature's start). After `partial` the tree stays at its last green checkpoint and the next feature builds on it.
- **Depends-on**: soft. A feature whose dependency failed is still attempted.
- **Retry pass**: if budget remains after the last feature, each `failed`/`partial` feature gets one more attempt, in order, with its earlier failure summary as Coder feedback.
- **Run verdict**: `full_green` (all done), `partial` (at least one done or partial), `no_progress`, `stack_unknown`, `error`. CLI exit codes stay as today (`no_progress` = 2).

Within a feature, the Coder still runs all tasks before one verify, as in the trial (verifying after every task risks reverting necessary intermediate steps, e.g. a TypeScript build that only compiles once two tasks are in). "One task at a time" in the status line means one **feature** at a time.

### 5.6 Rules and standards fed to agents (goal 4, judging point 2)

- The Analyst collects rules files from the target repo, up to a size cap (builder's call, about 12k chars, most specific first): `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.cursor/rules/**`, `.github/copilot-instructions.md`, `CONTRIBUTING.md`, `**/SKILL.md`, `skills/**`, `docs/**/*standard*`, `docs/**/*guideline*`.
- A factory-level `rules/` folder (new, in this repo) holds whatever the organisers hand out (the "skills pack": e.g. "login uses Potato", "screens use Sunset UI"). Drop-in markdown, no code change.
- Rules go to the Manager, Planner, Coder (Aider gets them as `--read` files) and Reviewer. The Reviewer checks the diff against `checklists/standards.md` + rules.
- The organisers' slide says a rule needs a checker. Where a rule is checkable by a test, the Planner is told to include it in the acceptance criteria so the Test Writer tests it.

### 5.7 Hold-out tests (goal 4, judging point 5)

- The Test Writer returns two groups in one reply: `files` (visible) and `holdout_files` (one extra file of edge cases for the same acceptance criteria). Both go through the right-reason check together, in the repo, before the loop.
- Hold-out files are then moved out of the repo to `run_dir/holdout/<feature_id>/` and never shown to the Coder.
- When the visible tests are all green: copy the hold-out files in, run the suite, remove them again. Hold-out failures go back to the Coder as `"N hidden checks fail: <test names>"` (names only, never code). The loop continues as a normal failed verify (no revert, since visible tests are green and checkpointed).
- Feature done requires hold-out green. Then the hold-out files are committed, so later features protect them.
- If the cap or budget ends with hold-out red, the hold-out files are not committed; the report lists them as failing hidden checks.
- If the Test Writer returns no hold-out file, the feature proceeds without one and the report says so.

### 5.8 Secrets scan (goal 4)

New `factory/secrets.py`. Before every commit the orchestrator makes, scan added lines of the diff against the last commit for key-shaped strings: private key blocks, `AKIA…`, `gsk_…`, `sk-or-…`, `sk-…` (long), `ghp_…`/`github_pat_…`, `xox[bp]-…`, and `password|secret|token|api_key = "<long literal>"`. If `gitleaks` is on PATH, run it too (`gitleaks protect --staged` or equivalent; builder's call). A hit is treated like a failed verify: reset to the checkpoint, feedback to the Coder "remove the secret, read it from config/env", logged as `secrets_found` with the file and line, never the value.

### 5.9 Reviewer cap (trial lesson 1)

`reviewer_max_rejections` (default 1) per feature. Once reached, a feature with green visible and hold-out tests is `done` with `reviewer_approved=false`, and the report lists the unresolved review points. Reviewer errors stay non-fatal as today.

### 5.10 Status report (goal 2)

- A template file `templates/status.md` with `{placeholders}`, initially the slide-20 shape. The format is still a draft, so changing it on Saturday is a template edit.
- The Reporter process (already exists) writes `status.md` next to `status.json` every `status_interval_s` (default 180; slide says "every few minutes"), and to `runs_root/latest-status.md`. Optional `status_export_path` in `factory.toml` copies it wherever the organisers say.
- Fields, all computed from the run itself (event log and git), never typed by a person:
  - `team`: `team_name` setting.
  - `time`: local time HH:MM.
  - `task`: `i of n · <feature title>` (before the Manager finishes: `0 of ? · understanding the problem`).
  - `station`: map of the current agent to an SDLC word: analyst/manager → `understand`, planner → `plan`, test_writer → `test`, coder → `build`, verifier → `verify`, reviewer → `review`, done → `done`.
  - `tests`: passing of total from the latest test run of the whole suite (known-failing baseline tests count in total, not in passing).
  - `commits`: commits made by the factory in this run so far (`git rev-list --count <start>..HEAD`).
  - `cost`: `$0.00 so far · <tokens> tokens` (free models). An optional price table per model alias in `factory.toml` turns tokens into dollars if the organisers want real numbers.
  - `stuck on`: `nothing`, or the most recent of: waiting for answers, rate limited (429s in the last 5 min), a feature failed, the last error.
- `status.json` gains the same fields plus the feature list, for the screen.

### 5.11 Control screen (goal 2)

Extends `factory ui` (stdlib `ThreadingHTTPServer`, 127.0.0.1 by default, `--host` flag to show it on another laptop). Styled with the Coditas web brand (`coditas-web` skill: colours, type, components). No external network assets at run time (event wifi), so fonts fall back to a system stack if not bundled.

Pages (one HTML file plus a small JS file is fine):

- **New run**: problem statement (textarea, or upload a `.md`/`.txt`); repo URL or local path; branch/ref (optional); stack (auto or a profile name) and test command override (optional); coder (aider/openhands); push results toggle (off by default); team name. Start button.
- **Run view**: header with run id, verdict and elapsed / budget left; the slide-20 status block as text; feature list with state chips (pending, running, done, partial, failed); current station; tests passing; commits; tokens; questions panel with an answer box per question and the countdown; a live tail of the event log (last 50 events, polled); buttons: Stop, Restart (resume), Open report.
- **Runs**: past runs with verdict, features done, duration; click to open.

API (JSON):

| Method and path | Does |
|---|---|
| `GET /api/runs` | list runs (from `runs_root`) |
| `POST /api/runs` | start a run; refuses (409) if one is already running |
| `GET /api/runs/<id>` | status.json + features + questions + answers |
| `GET /api/runs/<id>/events?after=<n>` | event log lines after n |
| `GET /api/runs/<id>/status.md`, `/report.md` | text |
| `POST /api/runs/<id>/answers` | save answers |
| `POST /api/runs/<id>/stop` | stop the run process tree (existing `_kill_tree`); the repo is left at the last checkpoint |
| `POST /api/runs/<id>/resume` | start `factory resume <id>` |

The screen starts runs as a subprocess (`python -m factory.cli run ...`) and records `{run_id, pid}` in `runs_root/active.json`, so the UI can be restarted without killing a run and a run survives a closed browser. Request bodies are size-capped; repo URL and paths are validated (no shell; argv lists only).

### 5.12 Intake and resume

- `factory run --problem <file> --repo <url-or-path> [--ref <ref>] [--stack <name>] [--test-cmd "<cmd>"] [--coder ...] [--push] [--no-questions]`. `--request` stays as an alias of `--problem`; `--repo` keeps accepting a path.
- A URL is cloned once into `workspace/<slug>` (the pristine copy, never edited, as TinyDB today) using the user's own git credentials; an existing clone is fetched and checked out at the ref.
- `run_dir/state.json` records the features, each one's status and commit range, and the last green sha. `factory resume <run_id>` reuses the run copy, resets it to the last green sha, and continues from the first feature not `done`, with a fresh `run_budget_s` (the operator restarted it deliberately).
- **Push (off by default)**: when on, after each `done` or `partial` feature, push the run copy's HEAD to branch `factory/<run_id>` on the original URL. A push failure is logged and shown, never fatal.

### 5.13 Delivery: where the finished code ends up (Claude's call; confirm with the organisers)

The organisers have not said how they collect the code or run their hidden tests. Their deck only says "we test what it built". Until they do, the factory delivers the result in all three places, so any reasonable collection method finds it:

1. **The run copy** `runs_root/<run_id>/repo`, at the last green commit, with the full `factory:` commit trail (as today).
2. **A local branch** `factory/<run_id>` in the pristine clone (the repo or path we were given), fetched from the run copy after each `done` or `partial` feature. The checked-out branch and working tree of the pristine clone are never touched, so the trial's `pristine_changed` safety check stays, narrowed to "HEAD and working tree unchanged" (refs under `factory/` may change).
3. **Pushed** to branch `factory/<run_id>` on the original URL, only when the push toggle is on (5.12).

The report and the screen show the final sha and the branch name and print the commands to check it out. If the organisers ask for something else (e.g. a merge into `main`, a PR, a zip), that is a small delivery step added Saturday morning.

Hidden tests are assumed to call the code's own API, the way its existing tests do. To cut down on guessing names: the Manager copies any names, signatures, routes or file paths given in the problem statement into the features' acceptance criteria as **fixed contract**, and the Planner and Test Writer must use them verbatim. Hidden tests that need a running server (HTTP checks) are out of scope here, along with the browser checks in goal 5. If the reveal needs them, a profile gets an optional `start_cmd`/`stop_cmd` around the test command.

### 5.14 Evals

- Keep the TinyDB evals and hidden tests; they are the regression bar (29/29 target; re-run at least 01 and 02 after the refactor, all four if quota allows).
- Add one small Node practice repo (builder picks: MIT licence, tests run in seconds with Jest or Vitest, a few hundred lines) with 2 requests and hidden tests, to prove the language-agnostic path.
- Add one multi-feature problem statement (3 features) on TinyDB to prove the feature loop, statuses and resume.
- The eval runner uses the profile's test command for scoring, and skips questions.

## 6. Testing

Unit tests (fakes for LLM and Coder, as in the trial) for: profile detection on fixture repos; JUnit parsing from sample reports of jest-junit, vitest, surefire, gradle, go-junit-report, dotnet trx-to-junit (or the junit logger), cargo/nextest, rspec; new-test identification by set difference; known-failing baseline; Manager schema and limits; questions wait/timeout; feature loop outcomes (done, partial, failed, retry pass); hold-out move/copy/remove and its feedback; secrets scan patterns (and that values never reach the log); reviewer cap; status template rendering; resume from state.json; UI endpoints over a real local server. Full suite must stay green on Windows and the Mac.

Existing tests (Claude's call): the 238 trial tests may be updated where this design deliberately changes behaviour. Examples: `baseline_red` becomes known-failing tests; the default budget changes; `run_pipeline` takes a problem and features instead of one request; eval scoring moves from the `tests.hidden.` classname prefix to set difference. Every such change is listed in the commit message. No compatibility shims for the old signatures. The behaviours those tests protected (checkpoint and revert, protected files, right-reason check, best-effort reporter) keep their tests. The TinyDB evals are the end-to-end regression bar.

Status collection (Claude's call): the status report is a file (`status.md`, `latest-status.md`, optional `status_export_path`) and is also served by the control screen at `GET /api/runs/<id>/status.md` and `GET /status.md` (latest run). If the organisers want it pushed somewhere (a webhook, a chat message), that is a small sender added on the day.

End to end: TinyDB evals (Python), the Node practice repo, the multi-feature TinyDB problem, and one run started and resumed from the control screen.

## 7. Risks

- **Free-tier quota.** A 7-feature problem is roughly 7x the trial's calls. Mitigations: cheap alias for the Analyst and status work; the Reviewer cap; retries bounded; add the organisers' free sources to `litellm.yaml` as soon as they arrive.
- **Unproven stacks.** Go, .NET, Rust, Ruby profiles are untested end to end. The LLM fallback and the screen's test-command override are the safety net.
- **Hold-out tests that are wrong.** They pass the same right-reason check as visible tests, and failing them never reverts green visible work; at worst a feature ends `partial`.
- **Refactor breaks the trial path.** The TinyDB evals are run before calling it done.

## 8. Left to the builder

Exact regexes (right-reason per stack, secrets, symbol extraction); the per-run Python venv mechanism; how the Node practice repo is chosen; the screen's layout details within the Coditas brand; whether the UI is one page with sections or several; file and module names beyond those named here; default values not stated above.
