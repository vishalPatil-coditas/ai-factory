# The factory: how it works, how it checked itself, what it decided

This repo is a software factory. You give it a problem statement and a git repo. It splits the problem into features and builds each one test-first, with a team of agents that talk to models only through one LiteLLM proxy. It leaves commits on a delivery branch `factory/<run id>`, and can push it and open a pull request. The pipeline is plain Python in a fixed order. No model decides what runs next, and no model decides pass or fail. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). How to run it: [INSTRUCTION.md](INSTRUCTION.md).

## 1. How the factory works

| # | Station | Job | Output |
|---|---|---|---|
| 1 | Intake + stack | Copy the repo, detect the language and test runner, install dependencies, run the existing tests once | Baseline of passing and known-failing tests |
| 2 | Analyst | Read the file tree, symbols, one example test and the rules files | `CONTEXT.md`, `RULES.md` |
| 3 | Manager | Split the problem into 1 to 8 ordered features, ask up to 5 questions, record assumptions and fixed names | `features.json` |
| 4 | Planner | One feature into acceptance criteria and up to 6 tasks | `plans/<feature>.json` |
| 5 | Test Writer | Write tests before the code: visible tests and one hold-out file the Coder never sees | Test files, committed |
| 6 | Coder (Aider; OpenHands optional) | Change the source until the tests pass. Never touches tests | Edits in the run copy |
| 7 | Verifier (a script) | Run the repo's tests and read the JUnit XML | Pass or fail |
| 8 | Reviewer | Check the diff against `checklists/standards.md` and `rules/` | Approved, or required changes |
| 9 | Reporter (a script) | Write `status.md` every 3 minutes and `report.md` at the end | Status and report |

Stations 4 to 8 run for each feature, each on top of the last green commit. A feature that cannot go green is reset and the next one continues. After the last feature, failed or partial ones get one retry if budget remains.

## 2. How it tested its own work

Each gate below exists in the code. A gate that finds a problem reverts the change to the last green commit and sends the finding back to the Coder.

- **Test-first per feature.** The Test Writer writes tests before any code. New tests must fail, and fail for the right reason (the feature is missing, not a broken test). Otherwise the Test Writer is asked again, up to 2 times.
- **The repo's own suite, read from JUnit XML.** The Verifier re-runs the whole suite and reads the XML report. A crash, a timeout, a missing report or zero tests is never green. Every test that passed at the baseline must still pass.
- **Hold-out tests.** Edge-case tests are kept outside the repo while the Coder works. When the visible tests are green they run once. The Coder hears only the names of the ones that fail.
- **Protected files.** The Coder cannot change or add tests, test config or skip markers. A violation is reverted.
- **Reviewer against the checklist.** The Reviewer checks the diff against `checklists/standards.md` (house standards, OWASP-style secure coding, clean code) and `rules/`. It may reject a feature up to twice, and a rejection must cite a checklist item, a security problem or an acceptance criterion.
- **Secrets scan** of every added line before each commit (built-in patterns, plus `gitleaks` if installed).
- **Security gate.** `semgrep` on added lines and `pip-audit` / `npm audit` on added dependencies, when those tools are installed. A missing tool is skipped and logged.
- **Standards scan.** A code scan of added lines for the house rules in `rules/`: login with Potato, and Sunset UI for web UI when the repo uses it.
- **Destructive-operation guard.** Added code that drops a database, truncates a table, force-pushes and similar is blocked before anything runs it. Database URLs and cloud credentials are removed from the environment at run start.
- **Build check.** For stacks with a build command, the code is built after each green loop and once at the end.
- **Pristine check.** At the end the factory confirms that the original repo was not changed.

## 3. The decisions it made, and why

### (a) Built into the factory

- **A fixed pipeline in plain code.** A model only writes plans, tests, code and reviews. Why: the order is predictable and a run can be resumed.
- **The test runner is the only judge of green.** The Verifier reads JUnit XML, never console text and never a model's opinion. Why: a model can say "looks fine" about code that fails.
- **Every model call goes through one LiteLLM proxy, with four aliases** (`planner`, `reviewer`, `cheap`, `coder`). Why: swapping models is a one-file edit (`litellm.yaml`), and all usage and rate limits show in one place.
- **Aider is the default Coder.** Why: it was the simplest to get working. OpenHands is optional and has only been run live on Windows.
- **Tests first, and a right-reason check.** Why: a test that fails because it is broken proves nothing.
- **Hold-out tests the Coder never sees.** Why: they catch gaps in the visible tests.
- **Fix-loop cap of 5 per feature, and a time budget per feature and per run**. Why: free or slow models stall, and a run must end with a report.
- **The Reviewer can reject at most twice per feature.** After that, green work ships and the open points go in `report.md`. Why: in trials the Reviewer's demands were sometimes wrong or contradictory, and it blocked work that was already green.
- **Revert to the last green commit on any regression.** Why: every failure then costs one loop, not the whole feature.
- **No edits after Start.** Nobody changes the code, tests or prompts of a run. People may only watch, answer questions, stop and resume, and send a change request. Why: it is a rule of the event, and it keeps the result the factory's own work. The original repo is never edited; work happens on a copy.
- **Questions are bounded.** Only blocking questions wait, for at most 120 seconds, then the Manager's stated assumption is used and the report says so. Why: the factory must run alone.
- **Merge and deploy are off by default.** Merge needs a green verdict, an approving Reviewer, a passing build and no waived secrets or standards hits. Why: a person decides to ship.
- **A change request retires only the tests it names**, in a separate `factory: retire` commit. Why: earlier tests stay protected, and the retirement can be audited.

### (b) On this problem

<!-- TEAM: fill this in from the run folder `<runs folder>/<run id>/` (default `../factory-runs/<run id>/`):
     - `features.json` for the feature split and the Manager's assumptions
     - `questions.json`, `answers.json`, `answers-used.json` for the questions asked and the answers given or assumed
     - `impact.json` and `changes/*.impact.json` for tests retired, and `state.json` for the retired list
     - `report.md` (warnings, unresolved review points) and `events.jsonl` (`standards_waived`, `security_waived`, `review_capped`) for waivers
     Replace each placeholder below with real content, then delete this comment. -->

- _<feature split: the features the Manager chose, in order, and why>_
- _<questions asked and the answers (or the assumptions that were used)>_
- _<tests retired for a change request or for the problem statement, and any waivers>_

## 4. Where it got stuck, and what we did

### (a) Known limits of the factory

- Only Python (pytest) and Jest are proven end to end. The other stack profiles are unit-tested only. Everything runs on the repo's own test command, so tests that need a running server or a browser are not supported.
- The Reviewer is a model and can be wrong. The cap stops it blocking green work. House standards are only as good as the rules in `rules/`, which are cut at about 12,000 characters.
- Hold-out tests share the Test Writer's reading of the problem. They catch gaps in the visible tests, not a misread requirement.
- A feature with no valid new tests can still end `done`. Then green only means the old suite is intact, and `report.md` warns about it.
- Models can be slow or hit rate limits. Time budgets are checked between steps, so a feature can overrun by one coder call or one test run.
- One run at a time, on one repo. Resume is impossible before the Manager has produced features.
- The factory has only been run on Windows. The macOS and Linux code paths were read, not run. There, Stop may leave a coder or test process running.
- The security gate needs `semgrep`, `pip-audit` or `npm`, which the factory does not install. Without them it only reports `security_skipped`.

### (b) On this problem

<!-- TEAM: fill this in from the run folder `<runs folder>/<run id>/`:
     - `report.md`: verdict, the features table (status, attempts), warnings, failed or partial reasons
     - `status.md` (the "stuck on" line) and `latest-status.md` in the runs folder
     - `events.jsonl`: look for `revert`, `feature_end` with status `failed` or `partial`, `review_capped`, `budget_exceeded`, `run_resume`, and failed `llm_call` events (rate limits, timeouts)
     - `state.json`: each feature's status and attempts
     - `<run id>.console.log` (next to the run folder, for runs started from the screen)
     Replace each placeholder below with real content, then delete this comment. -->

- _<what stalled> — <what we did>_
- _<what stalled> — <what we did>_
- _<what stalled> — <what we did>_

## 5. Logs and prompts

Agent logs and prompts are in [`factory-logs/`](factory-logs/).

<!-- TEAM: the factory does not write `factory-logs/` itself. Copy into it: from the run folder `events.jsonl`, `status.md`, `report.md`, `features.json`, `plans/`, `CONTEXT.md`, `RULES.md`, `junit/`; and the repo's `prompts/` folder (the prompt templates the agents were given; the filled-in prompts are not saved). -->

