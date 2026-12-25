# Architecture of the factory (v2)

This document explains how the factory is built and why. Use it to operate the factory on Saturday and to present it to the judges. Every claim names the module that does the work. Paths are relative to the repo root.

Read it with [README.md](../README.md) (commands and settings) and [docs/BUILD-GUIDE.md](BUILD-GUIDE.md) (what to do on the day).

## 1. Overview

The factory is a Python program with a fixed order of steps. It is not an AI that decides what to do next. You give it a **problem statement** and a **repo** (a git URL or a local path). It reads the code, splits the problem into up to 8 ordered **features**, and builds each feature in turn. For each feature it writes tests first, lets a coder change the source until the tests pass, has a reviewer check the diff, scans for secrets, and makes a git commit. When it is done, the code sits on a git branch. It writes a status report every few minutes, and a final report. Models are only used for writing (plans, tests, code, reviews). **A test runner decides pass or fail, never a model.** All model calls go through one local LiteLLM proxy, so the models can be swapped by editing `litellm.yaml`.

### How it maps to the judging list

The organisers judge on eight points. The list is in order of weight.

| # | Judging point | What answers it | Section |
|---|---|---|---|
| 1 | The feature works: hidden tests pass, nothing earlier breaks | Tests first, the Verifier reads JUnit XML, earlier tests must keep passing, regressions are reverted, hold-out tests, fixed contract names; a change that replaces tested behaviour retires only the tests it names, in an audited commit | 4, 6 |
| 2 | House standards | `rules/` folder and the repo's own rules files go to the agents; the Coder's prompt carries secure-coding and clean-code rules; the Reviewer checks the diff against `checklists/standards.md` (house standards, secure coding after the OWASP Top 10, clean code) and the rules | 5 |
| 3 | Runs alone | Run loop with saved state, resume, bounded waits, budgets, defaults for unanswered questions; status POSTed to the organisers' URL; failed CI or deploy becomes an issue and a change request | 6, 7, 8 |
| 4 | Agent team | Stations with one job, one input and one output each | 3 |
| 5 | Checks itself | Right-reason rule, hold-out tests, destructive-operation guard (code, commands, environment), secrets scan, security gate (semgrep with OWASP Top 10 rules, dependency audit), reviewer cap and cited-reason gate, JUnit as the only judge; one guardrails table in the report and status JSON; a traceability ledger (criterion, tests, commit, gates) in the report and PR | 4, 7 |
| 6 | Knows the code | Analyst context (file tree, symbols, an example test), rules collection, stack detection | 5 |
| 7 | Cost and time | Token counts per call, optional price table, per-run and per-feature time budgets | 10 |
| 8 | Control screen | Local web page to start, watch, answer, stop and resume | 9 |

### The whole run

```mermaid
flowchart TD
    INPUT["Problem statement + repo URL or path<br/>(control screen or CLI)"] --> INTAKE["Intake<br/>pristine clone + run copy"]
    INTAKE --> STACK["Stack resolution<br/>detect profile, else LLM profile, else ask operator<br/>install deps, baseline test run"]
    STACK -->|"nothing works"| SU["Verdict: stack_unknown"]
    STACK --> ANALYST["Analyst<br/>CONTEXT.md and RULES.md"]
    ANALYST --> MANAGER["Manager<br/>problem to 1-8 ordered features<br/>+ questions + assumptions"]
    MANAGER --> Q["Questions<br/>blocking ones wait up to the timeout<br/>else defaults"]
    Q --> LOOP{"Next feature?"}
    LOOP -->|"yes"| FEAT["Per-feature pipeline<br/>(second diagram)"]
    LOOP -->|"needs a failed one"| SKIP["Skipped, with the reason"]
    SKIP --> LOOP
    FEAT --> OUT{"Outcome"}
    OUT -->|"done or partial"| DELIVER["Update delivery branch<br/>factory/run_id<br/>optional push"]
    OUT -->|"failed"| RESET["Reset to last green commit"]
    DELIVER --> LOOP
    RESET --> LOOP
    LOOP -->|"no more"| RETRY["Retry pass<br/>failed and partial features once, if budget remains<br/>skipped ones whose dependency is now built"]
    RETRY --> VERDICT["Verdict<br/>full_green, partial, no_progress"]
    VERDICT --> REPORT["report.md + final status.md"]
    REPORTER["Reporter process<br/>status.md every 180 s"] -.-> REPORT
```

### The loop for one feature

```mermaid
flowchart TD
    S["Feature request<br/>from Manager"] --> BASE["Baseline test run<br/>known-failing tests recorded"]
    BASE --> PLAN["Planner<br/>plan, up to 6 tasks"]
    PLAN --> TW["Test writer<br/>visible tests + hold-out tests"]
    TW --> RR{"New tests fail for<br/>the right reason?"}
    RR -->|"no, up to 2 repairs"| TW
    RR -->|"yes"| STASH["Hold-out files moved out of the repo<br/>commit: tests"]
    STASH --> CODE["Coder edits source<br/>one call per task"]
    CODE --> PROT{"Protected file touched?<br/>or skip marker added?"}
    PROT -->|"yes"| REV["Revert to checkpoint<br/>feedback to coder"]
    PROT -->|"no"| VER["Verifier: run tests, read JUnit XML"]
    VER --> OK{"Old tests still pass<br/>and new tests not worse?"}
    OK -->|"no"| REV
    OK -->|"yes"| SEC{"Secrets scan clean?"}
    SEC -->|"hit"| REV
    SEC -->|"clean"| CP["Green checkpoint commit"]
    CP --> VG{"All visible tests green?"}
    VG -->|"no"| CODE
    VG -->|"yes"| HO{"Hold-out tests green?"}
    HO -->|"no, names only"| CODE
    HO -->|"yes"| RV["Reviewer<br/>diff vs standards and rules"]
    RV -->|"approved, or rejected once already"| DONE["Commit hold-out tests<br/>commit: feature done"]
    RV -->|"first rejection"| CODE
    REV --> CODE
    CODE -.->|"loop cap 5 or time budget"| FIN["partial if a checkpoint exists,<br/>else failed and reset"]
```

## 2. Where things live

| Part | Module |
|---|---|
| Command line (`setup`, `proxy`, `run`, `resume`, `eval`, `ui`) | `factory/cli.py` |
| Run loop, state, resume, delivery, `report.md` | `factory/runner.py`, `factory/state.py` |
| One feature: loop, checkpoint, revert, hold-out | `factory/orchestrator.py` |
| Agents | `factory/agents/` (`analyst.py`, `manager.py`, `planner.py`, `test_writer.py`, `reviewer.py`) |
| Coders | `factory/coders/` (`aider_coder.py`, `openhands_coder.py`, `openhands_worker.py`) |
| Verifier (JUnit, right-reason, protected files) | `factory/verifier.py` |
| Stack profiles and detection | `factory/stacks.py`, `factory/stack_setup.py` |
| Repo intake and delivery | `factory/intake.py`, `factory/workspace.py` |
| Questions | `factory/questions.py` |
| Plan approval | `factory/approval.py`, `factory/spec.py` |
| The spec saved in the target repo | `factory/spec.py` (`commit_spec`, `earlier_specs`), `finish_spec` in `factory/trail.py` |
| Size of a run | `factory/sizes.py` |
| Secrets scan, security gate | `factory/secrets.py`, `factory/security.py` |
| Superseded tests (change impact) | `factory/supersede.py`, `prompts/change_impact.md` |
| Status POST, auto-tickets, ledger and PR description | `factory/status_push.py`, `factory/tickets.py`, `factory/ledger.py`, `prompts/pr_summary.md` |
| Status and run log | `factory/reporter.py`, `factory/events.py`, `templates/status.md` |
| Model client and proxy check | `factory/llm.py`, `litellm.yaml` |
| Process runner | `factory/proc.py` |
| Control screen | `factory/ui_server.py`, `ui/` |
| Prompts, standards, rules | `prompts/*.md`, `checklists/standards.md`, `rules/` |
| Settings | `factory.toml`, `factory/config.py` |

The orchestration is plain code. Prompts live in `prompts/` and are filled in by `factory/prompts.py`. A model reply that must be JSON is validated with pydantic (`factory/schemas.py`) and retried up to `json_retries` times (3) with the error fed back (`factory/llm.py`, `complete_json`).

## 3. The agent team

Each station has one job. The **model alias** is the name the factory sends to the proxy; `litellm.yaml` maps it to a real model. There are four aliases: `planner`, `reviewer`, `cheap`, `coder`.

| Station | Job | Input | Output | Alias | Code |
|---|---|---|---|---|---|
| Stack resolver | Work out how to install and test the repo. Last resort: propose a profile | Repo files, manifests | A stack profile and a baseline test result | `planner` (only for the fallback) | `factory/stack_setup.py`, `prompts/stack_profile.md` |
| Analyst | Describe the codebase | Repo at the start | `CONTEXT.md`: file tree, symbol index, one example test, stack line, a short summary of conventions | `cheap` (the summary only) | `factory/agents/analyst.py`, `prompts/analyst.md` |
| Manager | Split the problem into features, ask questions, record assumptions, copy fixed names into a contract | Problem, `CONTEXT.md`, rules | `features.json`: summary, 1 to 8 features, up to 5 questions, assumptions | `planner` | `factory/agents/manager.py`, `prompts/manager.md` |
| Planner | Turn one feature into a plan | Feature request, context, rules | Plan: summary, acceptance criteria, up to 6 tasks, test plan | `planner` | `factory/agents/planner.py`, `prompts/planner.md` |
| Test writer | Write tests before the code, in the repo's own style | Plan, context, example test | Visible test files and one hold-out file of edge cases | `planner` | `factory/agents/test_writer.py`, `prompts/test_writer.md` |
| Coder | Change the source so the tests pass | One task, the plan, feedback from the last loop, rules files | Edited files in the run copy (no commits) | `coder` | `factory/coders/` (Aider by default, OpenHands optional) |
| Verifier | Run the tests and decide pass or fail | The run copy | Passed and failed test ids, crash flag | none (a script) | `factory/verifier.py` |
| Reviewer | Check the diff against the standards | Diff, `checklists/standards.md` plus rules, the plan and its contract, the test status (visible and hidden tests pass) | Approved, or a list of required changes | `reviewer` | `factory/agents/reviewer.py`, `prompts/reviewer.md` |
| Change impact | Decide whether a change replaces tested behaviour; name the superseded criteria and test ids | The change, its planned features, the built features' criteria, test ids of the last run | Additive or modifies, with criteria and test ids (code then retires them) | `planner` | `factory/supersede.py`, `prompts/change_impact.md` |
| PR summary | 3-6 sentences "What changed and why" for reviewers | The traceability ledger and plan summaries only | Text, labelled model-written; fixed fallback | `cheap` | `factory/ledger.py`, `prompts/pr_summary.md` |
| Orchestrator | Keep the order, checkpoint, revert, commit | Everything above | Commits, events, outcome | none (a script) | `factory/orchestrator.py`, `factory/runner.py` |
| Reporter | Write the status report | The event log and git | `status.json`, `status.md` | none (a script) | `factory/reporter.py` |

Notes:

- The Test writer is also called once more mid-run to rewrite its own visible tests if they are wrong (`revise_tests`). It may not touch the hold-out file.
- The Coder never sees the hold-out tests or the hidden-test code. It only hears the **names** of hold-out tests that fail.
- The Coder gets the rules file path (`RULES.md`). Aider passes it as `--read`; the OpenHands prompt lists it as a read-only file to follow (`factory/coders/base.py`, `coder_prompt`).
- Once the visible tests are committed, the Coder also gets them as read-only files (`CoderAdapter.test_files`, set per feature by `run_feature`; Aider `--read`, and the prompt says "Make these tests pass"). Hold-out files are never in that list: they are in `run_dir/holdout/` by then.
- The Test writer does not get the rules text. The Planner does, and is told to put checkable rules into the acceptance criteria, which the Test writer then tests.
- The models used in the trial are in the table in [README.md](../README.md#models-litellmyaml-proxy-key-sk-factory-local). On Saturday they are edited in `litellm.yaml` to the organisers' models.

## 4. How it checks itself

This is the core of "the feature works" (judging point 1) and "checks itself" (point 5).

**JUnit XML is the only judge.** `factory/verifier.py` runs the profile's test command and reads the JUnit XML report. It never reads console output to decide pass or fail. These cases count as `crashed`, which is never green:

- the report is missing, empty or not valid XML;
- the exit code is not one of the profile's OK codes;
- the exit code is not 0 but the report shows no failure;
- the command cannot start, or it runs longer than `test_timeout_s` (600). A timeout kills the whole process tree.

A stale report is deleted before every run. A test that is only skipped counts as neither passed nor failed. A run with zero tests (a "no tests" exit code, or an empty report) is `empty`, and is never green.

**New tests are found by set difference.** Test ids are `classname::name` from the report. New tests are the ids in a run minus the ids in the feature's baseline (`factory/orchestrator.py`, `_check_new_tests`). This works for any runner that gives stable ids, so no language-specific rule is needed.

**Known-failing baseline.** Before each feature the factory runs the whole suite once. Tests that already fail are recorded as known failing. They are ignored when deciding green, and listed in `report.md`. Only a crashed baseline stops a feature (`baseline crashed`). A crashed baseline at the very start sends the stack resolver to its fallbacks.

**Right-reason failure rule.** New tests must fail before the code exists, and must fail **because the feature is missing**, not because the test is broken. Each profile has regexes for the failure text (`right_reason`), for example `AttributeError`, `is not a function`, `cannot find symbol`. A setup error in a fixture never counts (`SetupError` tag in `factory/verifier.py`). If a test fails for the wrong reason, the Test writer is asked again, up to `test_writer_repairs` times (2), with the failure as feedback. If all attempts fail, the feature goes on **without new tests** and `report.md` warns that green proves nothing about it.

**Compile-crash rule.** In Go, Java, C#, Rust and typed TypeScript, a test that uses a missing symbol breaks the build and the runner writes no report. The factory accepts that as "red for the right reason" only if the profile's compile-error regexes match and **every** such error line names one of the new test files (`compile_crash_right_reason`). The number of new tests is then counted from the source with the profile's `test_decl` regex until the code compiles; after that the set difference takes over. Only the TypeScript path has been run end to end.

**Protected files.** The Coder may not change or add test files, test folders, or runner config (`conftest.py`, `jest.config.*`, `vitest.config.*` and so on), and may not edit the pytest table in `pyproject.toml`. It may not add skip markers (`.skip(`, `@Disabled`, `pytest.mark.skip` and so on). `protected_violations` compares against the commit that holds the new tests. Any violation reverts the loop and the Coder gets the list as feedback. Earlier features' tests are part of that commit history, so they are protected too.

**Hold-out tests.** The Test writer returns two groups: visible tests and one hold-out file. Both are checked for the right reason together. Then the hold-out file is **moved out of the repo** to `<run dir>/holdout/<feature id>/`, and its by-products (for example `.pyc` files) are deleted. The Coder works only against the visible tests. When all visible tests are green, the factory copies the hold-out file in, runs the suite, and removes it again (`holdout_check`). Failures go back to the Coder as `N hidden checks fail: <test names>`. Names only, never test code. When the feature is done, the hold-out file is committed (`factory: fN/M hold-out tests`) so later features keep it green. If the hold-out tests have no ids of their own, they are dropped with a log line (`holdout_dropped`).

**Regression revert.** After each coder loop the factory runs all tests. The loop is kept only if every test that passed at the baseline still passes, lint passes (when `lint_cmd` is set) and the number of new passing tests did not go down. Otherwise `reset_hard` returns the repo to the last checkpoint (`git reset --hard` plus `git clean -fd`) and the failure summary becomes the Coder's feedback (`factory/orchestrator.py`, `run_feature`). When a loop's new tests all pass and only earlier tests fail, the suite runs once more first (`loop-N-again`): if they pass then, the second run counts and `flaky_tests` names them in the report. This does not cover the hold-out check.

**Ignored files.** `git reset`, `git clean -fd` and `git add -A` all skip files that `.gitignore` matches, so the tests could pass with a source file that the delivered branch does not have. After each Coder session, new ignored files with a source extension are deleted, the loop is reverted (`ignored_files`) and the Coder is told to use another path. Dependencies, build output and dot folders are left alone.

**Dropped criteria.** `make_plan` compares the plan with the feature's acceptance criteria, ignoring case and punctuation. If one is in neither the plan's criteria nor its assumptions, the Planner is asked once more, and the plan that misses fewer is kept. What is still missing is in the `plan` event (`missing_criteria`) and in the report.

**Reinstall on revert.** If the Coder changed a dependency file (`package.json`, `pom.xml` and so on), dependencies are installed again before verifying. If a later revert goes back past such a change, they are installed again for the old files, so a reverted dependency can not make a later loop falsely green (`restore`, event `reinstall_after_revert`).

**Destructive-operation guard** (`factory/guards.py`, `destructive_guard`). Nothing the factory writes or runs may wipe data, a repo or a machine. It works in three layers, all in code, none decided by a model:

- *Code, before it runs.* Every line the Test Writer or the Coder adds, in any file (source, SQL, migrations, scripts, `package.json`, Makefiles, CI workflows; not docs or lockfiles), is checked **before** install or tests run it. That is earlier than the secrets, standards and security scans, which look at code only after the tests have run it. A hit is reverted, never committed and never waived; the agent hears the file, line and rule (`destructive_blocked`, then `revert` with reason `destructive`). New test files are read directly, and a blocked test file is removed and the Test Writer asked again. A blocked test revision is rejected. *Hard* rules apply everywhere, test files included: `DROP DATABASE`/`SCHEMA`, `dropDatabase()`, `dropdb`, Redis `FLUSHALL`/`FLUSHDB`, `prisma migrate reset`, `rails db:drop`/`reset`, `manage.py flush`, `flyway clean`, `rm -rf` of `/`, `~` or `..`, `mkfs`, `dd of=/dev/…`, `git push --force`, `git filter-branch`, `gh repo delete`, `terraform destroy`, `kubectl delete namespace`, Docker volume removal, recursive S3 deletes. *Data* rules apply to source and migrations but not to test files, which reset their own test tables: `DROP TABLE` (allowed when the same change creates the table, as in a new migration's down step), `TRUNCATE`, `DELETE FROM` with no `WHERE`, delete-every-record ORM calls, `sync({force: true})`, `DROP COLUMN`.
- *Commands.* An install, test, build or lint command that matches a rule never starts (`refusal`); a model picks the stack profile's commands, so they are checked like code. A refused command fails its step with the reason, and an LLM-proposed profile is rejected with it as feedback.
- *Environment* (`guard_env`). At run start, before any child process exists, database URLs and cloud credentials (`DATABASE_URL`, `*_DB_URL`, `PG*`, `MYSQL_*`, `MONGO*_URI`, `REDIS_URL`, `AWS_PROFILE`, `GOOGLE_APPLICATION_CREDENTIALS`, `KUBECONFIG` and similar) are removed from the factory's environment, so a test cannot reach a real database even through code the scan did not recognise. The `env_guard` event lists the names, never the values. `guard_env_keep` keeps named variables, for example a local test database.

The Coder (Aider) runs with `--no-suggest-shell-commands`, so it edits files and runs no shell commands itself.

**Secrets scan.** Before each green checkpoint commit, `factory/secrets.py` scans the **added lines** of the diff for key-shaped strings (private keys, AWS, Groq, OpenRouter, OpenAI, GitHub, Slack, and `password`/`token`/`api_key` assigned a long literal). If `gitleaks` is on the PATH it also runs, and only its hits in changed files count. A hit reverts the loop and tells the Coder to read the secret from config or environment. The log records file, line and kind, never the value. The run log also replaces any value that contains `gsk_` or `sk-or-` with `[redacted]` (`factory/events.py`), and child processes do not inherit `*_API_KEY` environment variables (`factory/coders/base.py`, `child_env`).

**Security gate** (`factory/security.py`, `security_check`). Before each green checkpoint commit, after the secrets and standards scans: `semgrep` on the changed source files, keeping only findings on lines this loop added, and a dependency audit of dependencies that are new or changed in `requirements*.txt`, `pyproject.toml` (`pip-audit`) or `package.json` (`npm audit`, kept for those packages and what they pull in). So pre-existing issues never block a feature. Findings at or above `security_block_severity` (high) revert the loop and go to the Coder as feedback, once per (tool, rule, path); a finding kept after that is `security_waived`, shown in the review comment and report, and blocks an automatic merge. Lower ones are `security_advisory`. pip-audit gives no severity, so a known vulnerability in a new Python dependency counts as high. A missing tool, a tool error or a timeout is `security_skipped` and never blocks. `semgrep` and `pip-audit` are not installed by the factory; `security_semgrep_config = "p/default,p/owasp-top-ten"` (comma-separated, one `--config` each) downloads its rules (network); a local rules path runs offline; `--config auto` is never used.

**Superseded tests** (`factory/supersede.py`). A change request (and, with `supersede_initial`, the problem statement against the repo's own tests) gets one `planner` call (`prompts/change_impact.md`): additive, or modifies tested behaviour. For a modification it names the superseded acceptance criteria and the test ids, from the last JUnit report, that check the old behaviour. Only ids from that list are retired, at most `supersede_max_tests` (the rest are logged as `tests_supersede_capped`): a whole file when all its tests are named, else the single declaration (Python by `ast`, `it()`/`test()` in JS/TS, a method in brace languages; a parametrised test only when all its cases are named). The suite must then run with no other test lost, else the retirement is undone (`tests_supersede_failed`). It is committed as `factory: retire N superseded test(s) for <change>` listing the ids, logged as `tests_superseded`, saved in `state.superseded` and `<change>.impact.json` (resume never repeats it), and lands before the next feature's baseline, so the retired tests are not regressions. The feature that builds the new behaviour gets the superseded criteria in its request and writes replacement tests.

**Reviewer cap.** The Reviewer checks the whole feature diff once the visible and hold-out tests are green. It can reject once per feature (`reviewer_max_rejections`, 1). After that, green work ships and the unresolved points are listed in `report.md`. If the Reviewer call fails, the feature is still `done` with `reviewer_approved` empty. The Reviewer sees at most 20,000 characters of the diff: source first, then tests, with lock files named but not shown. When that cuts a file, `review_partial` is logged, the report names the file, and the automatic merge is blocked. **Reviewer gate.** The prompt allows a rejection only for (a) a quoted checklist item or rule, (b) a security problem or (c) a quoted acceptance criterion or contract name, and each required change must start with its reason. The orchestrator enforces this in code (`reviewer_cited_only`, on): a required change that cites none of them is dropped and logged as `review_uncited_dropped`, and a rejection left with no change counts as an approval, so the Coder never spends a round on a preference.

**One mid-run test revision.** If after `test_revision_after_loops` (2) loops the new tests still all fail while source has changed, the Test writer may rewrite its visible tests once. The revision is accepted only if the old tests still pass, it has at least as many new tests, and it adds no skip markers (`revise`).

### What the feature outcomes mean

| Outcome | Meaning | What happens to the tree |
|---|---|---|
| `done` | Visible and hold-out tests green, reviewed or review capped | Committed; later features build on it |
| `partial` | At least one green checkpoint, but not all green | Stays at the last green checkpoint; later features build on it |
| `failed` | No green checkpoint | Reset to the feature's start |
| `skipped` | A feature it needs (`depends_on`) failed or was itself skipped | Not touched: no attempt and no model call |

A **run verdict** is `full_green` (all features done), `partial` (at least one done or partial; a skipped feature rules out `full_green`), `no_progress`, `stack_unknown`, or `error` (`factory/runner.py`, `_verdict`).

## 5. How it knows the code

- **Stack resolution** (`factory/stack_setup.py`). In order: an explicit override (`--stack`, `--test-cmd`, or the screen fields); then profiles detected from marker files in `factory/stacks.py` (`DETECT_ORDER`); then a profile proposed by the `planner` model (two tries, regexes checked); then a blocking question on the screen asking for the test command. A profile is accepted only if its install commands succeed and the baseline test run does not crash. If nothing works the run ends `stack_unknown`.
- **Analyst context** (`factory/agents/analyst.py`). `CONTEXT.md` holds the file list from `git ls-files`, an index of public symbols (Python by `ast`, other languages by regexes from the stack profile, capped at 300 lines), one existing test file as a style example (the smallest one that declares tests), the stack and test command, and a short summary from the `cheap` model. It is cached per commit and profile in `<runs folder>/.context-cache`.
- **Rules collection** (`collect_rules`). The text of every file in the factory's `rules/` folder (except its own `README.md`) comes first, then the target repo's rules files: `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `.cursor/rules/**`, `.github/copilot-instructions.md`, `CONTRIBUTING.md`, `**/SKILL.md`, `skills/**`, `docs/**/*standard*`, `docs/**/*guideline*`. The result is cut at 12,000 characters and written to `RULES.md` in the run folder. See [rules/README.md](../rules/README.md).
- **Example test.** The Test writer gets the example test so new tests follow the repo's own layout, imports and naming (`example_test`). New test files must have `factory` in the file name, and hold-out files `holdout` as well, so the factory's files are easy to identify (`factory/agents/test_writer.py`).
- **Fixed contract.** The Manager copies names, signatures, routes and file paths from the problem statement into each feature's `contract`. The Planner and Test writer are told to use them exactly (`feature_request` in `factory/agents/manager.py`). After planning, `run_feature` copies the feature's contract into `Plan.contract` itself (`contract_of`), so the Test writer, Coder and Reviewer prompts show it under "Fixed contract (use these names exactly)" whatever the Planner returned. This is the main defence against hidden tests that call names we guessed wrong.

### Stack profiles

A profile (`StackProfile` in `factory/stacks.py`) holds everything that is language specific: marker files, install commands, the test command with a JUnit output flag, which files are tests, which are protected, the skip pattern, the right-reason and compile-error regexes, a test-declaration regex, and a symbol regex for the Analyst.

There are 9 built-in profiles:

| Profile | Detected by | Test command (short) | Status |
|---|---|---|---|
| `python-pytest` | `pyproject.toml`, `setup.py`, `pytest.ini`, `requirements*.txt` | `python -m pytest --junitxml` | Trial factory passed 29/29 hidden tests on TinyDB; v2 live runs: see the NOTES file |
| `node-jest` | `package.json` naming jest | `npx jest` with `jest-junit` | Practice repo `evals/repos/ts-shop` and hidden tests exist; v2 live runs: see the NOTES file |
| `node-vitest` | `package.json` naming vitest | `npx vitest run --reporter=junit` | Unit-tested only |
| `java-maven` | `pom.xml` | `mvn -q test` | No |
| `java-gradle` | `build.gradle*`, `settings.gradle*` | `./gradlew cleanTest test` | No |
| `go` | `go.mod` | `gotestsum --junitfile` | No |
| `dotnet` | `*.csproj`, `*.sln` | `dotnet test --logger junit` | No |
| `rust-cargo` | `Cargo.toml` | `cargo nextest run --profile ci` | No |
| `ruby-rspec` | `Gemfile` | `bundle exec rspec` with RspecJunitFormatter | No |

"Unit-tested" means detection, command building and JUnit parsing are covered by tests in `tests/`. It does not mean a real build was run. For anything that is not Python or Jest, check the first baseline run by hand (see the Saturday guide, section 3.12).

The Jest profile installs `jest-junit` with `npm install --no-save`, so it never shows up in the diff. For a repo without a lockfile it uses `npm install` instead of `npm ci`. For Python repos whose imports the factory's own interpreter can not satisfy, `factory/stack_setup.py` builds a per-run venv with `uv` inside the run folder.

## 6. How it runs alone

- **Run loop** (`factory/runner.py`, `run_problem`). Intake, run copy, stack, context and rules, Manager, questions, then features in order, a retry pass, the verdict, a check that the pristine repo is unchanged, the report. Before anything is created, a **proxy check** (`preflight` in `factory/llm.py`) fails fast if the LiteLLM proxy is not up.
- **State** (`factory/state.py`). `<run dir>/state.json` is rewritten after every step. It holds the stack profile, each feature's status and shas, the last green sha, the delivery branch, and the pull request number and url, and the overrides the run was started with (`--push`, `--merge`, `--deploy`, `--coder`, `--stack`, `--test-cmd`, `--no-questions`, `--team`), and the size of the run.
- **Resume** (`resume_run`). `factory resume <run id>` resets the run copy to the last green sha, re-applies the saved overrides and continues from the first feature that is not `done`. It gets a fresh `run_budget_s`. It refuses a run that stopped before the Manager finished.
- **Retry pass.** After the last feature, each `failed` or `partial` feature gets one more attempt, with its earlier failure summary as feedback, if budget remains (`retry_failed_features`).
- **Dependencies.** The Manager's `depends_on` is checked before every attempt (`blocked_by`). A feature that needs one that failed or was skipped becomes `skipped`, with a reason such as `needs f1, which failed` (event `feature_skipped`), and so on down a chain. A `partial` dependency does not block, because its working part is in the tree; it is logged as `dependency_partial`. When a retry or a resume builds what a skipped feature needs, that feature runs in the same pass. A feature whose dependency was never tried because the budget ran out stays `pending`. Features still run one at a time.
- **Change requests** (`factory/changes.py`). A change sent while the run is going (the run page's Change request box, or `factory change <run id> <file>`) is saved as `changes/cr-<time>-<nn>.md` in the run folder. Before each feature, and once more after the last one, the run gives every new request to the Manager with the original problem and the features already planned; the features it returns are numbered after the existing ones, appended to the run and built in the same pass, on the same branch. Their questions are not asked (defaults are used). `<name>.plan.json` (or `<name>.error` when the Manager failed) marks a request as taken, so Resume rebuilds the change features from it and never plans a request twice. A change that replaces tested behaviour retires the tests it names first (section 4, *Superseded tests*); every other earlier test stays protected.
- **Questions** (`factory/questions.py`). Only the Manager asks (and the stack resolver, for a test command). Questions are written to `questions.json`. Only `blocking` questions pause the run, for at most `question_timeout_s` (120 s). The run polls `answers.json` every 2 seconds. An unanswered question uses its default assumption, and `report.md` says which answers were assumed. With `--no-questions` the run never waits.
- **Plan approval** (`factory/approval.py`, `factory/spec.py`). With `approval = "required"` the run stops between the Manager and the first feature. It writes the plan to `spec.md` (features, acceptance criteria, what each feature needs, answers, assumptions, tests to retire), posts `approval.json` with the plan's digest, and polls `approval-decision.json` every 2 seconds for at most `approval_timeout_s`. A decision names the digest of the plan that was read, so an approval of an older plan never lets a newer one through. *Approve* builds the plan. *Request changes* gives the note to the Manager, which plans again, for at most `approval_max_rounds` plans. No decision ends the run `needs_input` with nothing built; `resume` shows the same plan again and uses a decision given in the meantime. The time spent waiting is added to the run's budget. A change request's plan goes through the same step; one that nobody approves is marked failed, the tests its impact check retired are put back, and it has to be sent again. Names on decisions are typed in and not checked. Decisions are kept in `state.json` and listed in the report.
- **The spec in the repo** (`factory/spec.py`, `spec_dir`). After the approval step and before the first feature, `_save_spec` commits the plan as `<spec_dir>/<run id>.spec.md` and makes that commit the last green sha, so a resume and a failed first feature go back to it and not past it. Event `spec_saved`. It is best effort: when the commit fails, or the repo's lint fails with the file in place, the run copy is reset and the run goes on without a spec. `*.spec.md` is protected in every stack profile and never counts as a test file. At the end `finish_spec` (`factory/trail.py`) adds *Added while the run was going* and *Result*; without the trail those two are missing. `earlier_specs` gives the Manager the newest specs (4,000 characters in all, at most half for one; goal, result, decisions, then units), without the quoted request. The file holds client wording, with only secrets redacted.
- **Budgets.** `run_budget_s` (10800) is the longest a run or a resume may work. The run's deadline is logged as a `budget` event (`deadline_ts`), which the control screen counts down. `feature_budget_s` (2400) is one feature. They are checked before each loop and between coder tasks. A coder call that has already started can finish first (up to `coder_timeout_s`, 300). A feature stops at whichever limit comes first.
- **Size** (`factory/sizes.py`). `--size` sets `max_features`, `run_budget_s`, `feature_budget_s` and `approval` together. `standard` sets nothing. `apply_overrides` applies the size before the other flags, so the order is: flag, size, `factory.toml`. The size is saved in `state.json`, so a resume keeps it even if `factory.toml` names another by then. In a `fix` the Manager may still return up to 8 features: with a limit of 1 it would be told to merge them, and the run would not see that the work is too big. More than one feature ends the run `needs_input` with a `size_stop` event, before the impact check removes any test. Evals always run as `standard`.
- **Process-tree kill** (`factory/proc.py`). Every long external command (coder, test run, install) goes through `run_with_timeout`. On timeout it kills the whole process tree: `taskkill /T /F` on Windows, `killpg` on macOS and Linux (the child is started in its own session). Without this, `npx` or `mvn` children keep running after the timeout. See "Running on a Mac" in the Saturday guide for what this does not cover.
- **Pristine safety.** The cloned or given repo is never edited. At the end `snapshot` compares its HEAD and working tree with the start. A change makes the verdict `error` (`pristine_changed`).
- **Errors.** Reporting, review, push, delivery and the status export are best effort: a failure there is logged and never changes a verdict (`_best_effort` in `factory/orchestrator.py`).

## 7. Delivery

The factory delivers in three places, because we do not yet know how the organisers collect code.

1. **The run copy**: `<runs folder>/<run id>/repo`, at the last green commit, with every `factory:` commit. Commit messages look like `factory: f2/5 tests: <title>`, `f2/5 green after loop 3`, `f2/5 hold-out tests`, `f2/5 done: <title>`.
2. **A local branch** `factory/<run id>` in the pristine repo (the clone in `workspace/`, or the path you gave). It is updated by a `git fetch` into that ref after each `done` or `partial` feature, so the branch you have checked out and its files are never touched (`deliver_branch` in `factory/intake.py`).
3. **A pushed branch** `factory/<run id>` on the original URL, only if the repo was a URL and push is on (`--push` or the box on the screen). A failed push is logged and shown. The last push is retried once at the end of the run.

`report.md` and the screen show the final sha, the branch name, and the checkout command.

### Delivery end: build, pull request, merge, deploy

After the last push, `_conclude` in `factory/runner.py` runs the delivery end, before `run_end`; none of it can change the verdict, and an aborted run skips it.

1. **Build check** (`build_command` in `factory/stacks.py`, `run_build` in `factory/verifier.py`). The finished code is built once in the run copy with the same scrubbed environment as the test runs: `npm run build` (or `npx tsc --noEmit`), `compileall` for Python, `gradlew build -x test`, `mvn -q -DskipTests package`. Event `build_check`. It runs whether or not push is on.
2. **Pull request** (`factory/ship.py`, through the `gh` CLI, only when push worked for the final head and the URL is on github.com). Opens a PR from `factory/<run id>` (draft unless `full_green` and the build passed), or updates the open one after a resume, with `report.md` minus local paths as the body (`render_report(for_pr=True)`). Then it posts a comment review (GitHub does not let an account approve its own PR) with each feature's reviewer verdict, required changes and standards hits, and the build result. Events `pr`, `pr_review`.
3. **Merge**, off by default (`--merge`). `merge_blockers` refuses unless the verdict is `full_green`, every feature has `reviewer_approved`, the build did not fail, and there was no `standards_waived`, `secrets_found`, `security_waived` or `review_partial` event. Then it polls `gh pr checks` (a repo without CI is treated as "no checks" after 60 s) and runs `gh pr merge --squash --match-head-commit <pushed sha>`; never `--admin`, `--auto` or `--delete-branch`. A repo that requires an approving review is reported as "a person must approve and merge". Events `pr_checks`, `merge`.
4. **Deploy**, off by default (`--deploy`, needs merge). Finds the deploy workflow (`deploy_workflow`, else an active one named like "deploy"), watches the run the merge started or triggers it with `workflow_dispatch`, and waits for its conclusion. Event `deploy`.

5. **Auto-tickets** (`factory/tickets.py`, `tickets`). When the PR's checks fail (on the merge path; with `tickets_wait_checks` also without a merge) or the deploy run fails, the factory opens a GitHub issue (`gh issue create`) naming the failing checks with a log excerpt (`gh run view --log-failed`, scrubbed by `secrets.redact`), and queues the same text as a change request, which the run plans on `resume`. At most `tickets_max` (3) per run, never the same failure (kind and check names) twice (`tickets.json`). Events `ticket`, `ticket_skipped`.

**The PR description** (`factory/ledger.py`, `pr_body`). At the top a 3-6 sentence "What changed and why" from one `cheap` call (`prompts/pr_summary.md`, given only the ledger and plan summaries, told not to invent anything), labelled as model-written; if the call is off (`pr_summary = false`), fails or returns nothing, a fixed summary computed from the run is used and labelled so. Then the **traceability ledger**: per feature the requirement, each acceptance criterion with the test ids that check it (from the JUnit reports; a test goes to the criterion sharing the most words with its name; unmatched tests are listed), the commit, and retired tests; then the **gate results** (right-reason, hold-out, secrets, standards, security, reviewer per feature, and the build), then the report. The body stays under GitHub's 65,536-character limit (60,000; the report is cut first, then the ledger, with a note). `report.md` has the ledger and gate results too. Event `pr_summary`.

`gh` needs `gh auth login` with the `repo` and `workflow` scopes (or `GH_TOKEN`). All of it is shown in `report.md` (*Delivery* section), in `status.json` (`delivery`) and on the run page; `status.md` keeps its fixed slide format.

## 8. The trail it leaves

Every run folder (`<runs folder>/<run id>/`, default `../factory-runs`) holds:

| File or folder | Content |
|---|---|
| `repo/` | The run copy with the commit trail |
| `events.jsonl` | Every step, one JSON line each: run start, environment guard, stack, manager, feature start and end, plan, tests written, coder call, verify, revert, destructive block, review, secrets, standards, security, delivery, push, questions, budget. Model calls carry token counts and latency. No secret values |
| `status.json` → `guardrails`, `usage_by_agent` | What every gate did (blocked, let through, skipped, environment names removed, reverts by reason) and per agent: calls, failed calls, tokens, model time. Also in `report.md` as the *Guardrails* table and the *Usage* table, and pushed to `status_url` with the rest of the status |
| `status.md`, `status.json` | Latest status report and the same data as JSON |
| `report.md` | Final report (below) |
| `state.json` | Features, last green sha, overrides. What `resume` reads |
| `features.json`, `questions.json`, `answers.json`, `answers-used.json` | The Manager's output, the questions, the answers, and which answers were really given or assumed |
| `CONTEXT.md`, `RULES.md` | What the agents were told about the code and the rules |
| `plans/<feature>.json` | The Planner's plan for each feature |
| `junit/<feature>/`, `baseline-junit/` | The JUnit files of each test run |
| `holdout/<feature>/` | The stashed hold-out tests |
| `problem.md` | The problem statement as given |

In the runs folder itself: `latest-status.md` and `latest-status.json` (newest run), `active.json` (the running job), `<run id>.console.log` (output of a run started from the screen) and `_inbox/` (problem files saved by the screen). If `status_export_path` is set, the status is also copied there.

**Status POST** (`factory/status_push.py`). With `status_url` set, the reporter process POSTs the status as JSON every `status_interval_s` and the run sends the final one. `status_fields` maps payload keys to status fields (`features_done`, `delivery.pr.url`), `{field}` templates or `=literals`, so the organisers' format is a config edit; empty sends tasks done, stage, tests, commits, cost and tokens. `status_headers` values read `${ENV}` names at send time (a secret-named header must). Each POST has a timeout and retries; unsent payloads wait in `status-outbox.jsonl` and are flushed first next time; a payload the server rejects (4xx) is dropped. Event `status_push` (host only).

**Status report** (`factory/reporter.py`, `templates/status.md`). A separate process rewrites it every `status_interval_s` (180 s), and the run writes the final one itself. The format is the one on slide 20 of the organisers' deck, which is marked "Draft". Changing it is an edit to `templates/status.md`.

```
# status · team agent-grid · 14:45
task:      3 of 7 · cleaning costs
station:   test
tests:     14 of 16 passing
commits:   23 so far
cost:      $0.84 so far · 52310 tokens
stuck on:  nothing
```

Every field is computed from the event log and git, never typed by a person:

- `task`: the current feature's index and title. Before the Manager is done: `0 of ? · understanding the problem`.
- `station`: understand (stack, analyst, manager), plan, test, build (coder), verify, review, done.
- `tests`: passing of total from the latest whole-suite test run.
- `commits`: commits in the run copy since the start (`git rev-list --count`).
- `cost`: tokens priced with `prices_per_mtok`; see section 10.
- `stuck on`: `waiting for answers (q1), 2m left`, `waiting for approval of the plan, 10m left`, `rate limited by the model provider` (a 429 in the last 5 minutes), `feature fN failed: ...` (in the last 10 minutes, with the features skipped for it), `error: ...`, or `nothing`.

**Final report** (`report.md`, from `write_report` in `factory/runner.py`): verdict, delivery branch and checkout command, push failure if any, final commit, stack and test command, a table of features (what each needs, status, attempts, new tests, hold-out, reviewer), warnings (done with no new tests, green but not approved by the reviewer, failed, partial or skipped reasons), the Planner's summaries, questions with answered or assumed, a Delivery section (build, PR, review comment, checks, merge, deploy), known-failing baseline tests, secrets findings, usage (tokens, calls, 429s, wall time) and test-quality notes.

## 9. Control screen

`uv run factory ui` serves a local web page (`factory/ui_server.py`, static files in `ui/`). It uses the Python standard library only, with plain HTML, CSS and JavaScript, polling every 2 seconds. It loads no external files, so it works on event wifi.

**What it shows.** *New run*: problem statement (typed, or loaded from a `.md` or `.txt` file), repo URL or path, ref, stack, test command, coder, size, a push box (off by default), "Merge when checks pass" (needs push) and "Deploy after merge" (needs merge) boxes, team name, a "skip questions" box, and "Approve the plan before building" (ticked by default, not for a `fix`; cleared by "skip questions", except for a `large` run, which the server then refuses until one of the two is unticked). *Run page*: the status block as text, the feature list with a state per feature, the current station, tests passing, commits, tokens, elapsed time and budget left, the plan waiting for approval with **Approve** and **Request changes**, the questions with an answer box each and the countdown, a live tail of events, the delivery branch with a copy button, the delivery lines (build, PR link, checks, merge, deploy), and the buttons **Stop** (asks to confirm), **Resume** and **Open report**. *Runs*: past runs, newest first.

A run is a **separate process** (`python -m factory.cli run ...`). `<runs folder>/active.json` records its id and process id. So a run keeps going if the browser closes or the screen server is restarted. Only one run at a time (a second start gets HTTP 409).

**API** (JSON unless noted):

| Method and path | Does |
|---|---|
| `GET /api/active` | The running job, or null |
| `GET /api/runs` | List runs from the runs folder |
| `POST /api/runs` | Start a run; 409 if one is active |
| `GET /api/runs/<id>` | `status.json` plus questions, answers and the plan waiting for approval |
| `GET /api/runs/<id>/events?after=<n>` | Event lines after `n`, 200 per page |
| `GET /api/runs/<id>/status.md`, `/report.md` | Text |
| `POST /api/runs/<id>/answers` | Save answers |
| `POST /api/runs/<id>/approval` | Approve the plan or ask for changes; 409 if that plan is no longer the one waiting |
| `POST /api/runs/<id>/stop` | Kill the run's process |
| `POST /api/runs/<id>/resume` | Start `factory resume <id>` |
| `GET /status.md`, `/status.json` | The newest status, for whoever collects it |

**Local-only security.** It has no login. It binds to `127.0.0.1` by default, and `cli.py` warns if you bind elsewhere. On every request it checks the `Host` header (and `Origin`, when sent): only `localhost`, loopback addresses and the bind host are allowed, which stops DNS-rebinding and cross-site calls. With `--host 0.0.0.0`, any IP address is accepted as Host but names such as `my-mac.local` are not, so use the IP. POST bodies must be `application/json` (this forces a browser preflight), are limited to 256 KB, and a stalled client is dropped after 30 seconds. Run ids must match `[\w.-]+` and be a direct child folder of the runs folder. Values that start with `-` are refused. Runs are started with an argument list, never through a shell.

## 10. Cost and time

- **Time budgets.** `run_budget_s`, `feature_budget_s`, `coder_timeout_s`, `test_timeout_s`, `install_timeout_s` (900), `question_timeout_s`, `approval_timeout_s`, all in `factory.toml`. Section 6 says how they are checked.
- **Token accounting.** Every proxy call is an `llm_call` event with prompt and completion tokens (`factory/llm.py`). Aider's own usage is parsed from its `Tokens: N sent, M received` lines and logged as `llm_call` events with alias `coder` (`factory/coders/aider_coder.py`, `factory/usage.py`). **OpenHands coder tokens are not counted.** The status and the report sum the events. Each proxy call also logs the model that really answered (`model`, from LiteLLM's `x-litellm-model-name` header) and the proxy's `retries` and `fallbacks`; Aider's calls do not carry this.
- **Dollars.** The free models cost nothing. If the organisers want numbers, add a `[prices_per_mtok]` table at the end of `factory.toml`, for example `planner = 0.5` (USD per 1M tokens, one price per alias for prompt and completion together). Without it the status shows `$0.00` and still shows tokens.
- **Free-model limits** (from the trial): Groq allows 8,000 tokens per minute per model and OpenRouter's free tier 50 requests per day. The proxy retries 5 times and falls back across providers (`litellm.yaml`); for the Coder it retries a rate limit once and a too-large request or a timeout never (`model_group_retry_policy`). A 429 shows up in the status as `rate limited`, the Coder's included.
- **Fail fast on provider errors.** Aider's output is read line by line; at its first rate-limit or request-too-large error line (`PROVIDER_ERROR` in `factory/coders/base.py`) the Coder is stopped instead of waiting out `coder_timeout_s`. The loop reverts, waits `provider_wait_s` (never past the deadline) and goes on with the same feedback; `provider_error_cap` errors in a row end the feature's loop. Each provider error Aider printed is a failed `llm_call` event.
- **Compile errors inside the Coder's session.** For a repo with `tsconfig.json`, Aider gets `--lint-cmd` running `python -m factory.typecheck`: `tsc --noEmit -p .` on the whole project, showing only errors in, or naming, the file just edited. The model fixes them before the loop's test run. Python repos need nothing: Aider's own linter compiles `.py` files.
- **What a revert undid.** After a revert of its change, the Coder's next prompt starts by saying the files are back at the last green checkpoint and lists the files it created that no longer exist. Runner output in feedback has no colour codes, and a line already shown is not repeated.
- **Reports per pass.** A retry or resume of a feature writes its JUnit reports as `pass2-…xml` next to the first pass's, instead of over them.
- **Fewer calls on purpose.** The Analyst summary uses the `cheap` model and is cached. The Reviewer is capped. JSON retries are bounded. The retry pass runs only if budget remains.

## 11. Known limits

Be honest with the judges about these.

1. **Only Python (pytest) and Jest are set up to be proven end to end** (TinyDB and the `ts-shop` practice repo, with our own hidden tests). The other seven profiles are unit-tested but unproven. The Saturday guide says to check their first baseline by hand. The LLM fallback and the screen's test-command override are the safety net.
2. **Only the repo's own test command.** Hidden tests that need a running server or a browser are not supported. Browser checks (screenshots, accessibility) are not built.
3. **House standards are only as good as the rules we are given.** `checklists/standards.md` is a placeholder. The rules text is cut at 12,000 characters. The Reviewer is a language model, so its judgement can be wrong; the cap stops it blocking green work.
4. **Hold-out tests share the Test writer's reading of the problem.** They catch gaps in the visible tests, not a misread requirement.
5. **A feature with no valid new tests can still be `done`.** Green then only means the old suite is intact. `report.md` warns when this happens.
6. **Budgets are checked between steps.** A feature can overrun by one coder call (300 s) or one test run (600 s).
7. **One run at a time, one repo.** Resume is impossible before the Manager has produced features, and it starts a fresh run budget.
8. **Free models are slow and sometimes hang.** Coder calls took up to about 5 minutes in the trial. Throughput on Saturday depends on the organisers' endpoint.
9. **Windows-only so far.** The factory was built and tested on Windows 11. See "Running on a Mac" in the Saturday guide for what to check on a Mac. In particular, on macOS and Linux, Stop in the screen and Ctrl+C in a terminal may leave a running Aider or test process behind (`factory/proc.py`, `factory/ui_server.py`, found by reading the code, not yet run).
10. **The evals** (`uv run factory eval`) score a run with hidden tests we wrote ourselves. They show the factory works; they are not the organisers' tests.
11. **Superseded tests depend on one model call.** The classifier can miss a test that encodes the old behaviour (the change then cannot go green) or name a valid one (capped by `supersede_max_tests`, logged and auditable in the `factory: retire` commit). Single-test removal works for Python, JS/TS `it`/`test` calls and brace languages; RSpec and anything not found exactly once is left in place and logged. For the problem statement the Manager does not flag modifications itself: the same classifier runs against the repo's own tests (`supersede_initial`).
12. **The security gate needs tools we do not install.** Without `semgrep`, `pip-audit` or `npm` it only reports `security_skipped`. `p/default` needs network on every run. pip-audit resolves unpinned requirements, which also needs network.
13. **Auto-tickets are built on resume.** They are raised at the delivery end, after the feature loop, so their change requests are planned when the run is resumed, not in the same pass. Without `--merge` the PR's checks are only watched with `tickets_wait_checks`.
14. **The ledger matches tests to criteria by words in their names**, not by what they assert; unmatched tests are listed separately. Runners that keep their reports in the repo (Maven, Gradle) leave no test ids for it.
15. **The status POST format is a guess until the organisers publish theirs**; change `status_fields` and `status_headers` on the day.
