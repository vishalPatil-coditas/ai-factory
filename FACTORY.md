# FACTORY.md

This repo is a software factory. You give it a problem statement and a git repo. It splits the problem into features, builds each one test-first with a team of agents, and delivers the work as commits on a branch `factory/<run id>`. The pipeline is plain Python in a fixed order: no model decides what runs next, and no model decides pass or fail.

This page covers the factory itself. Each run also commits its own `FACTORY.md` and `factory-logs/<run id>/` into the repo it delivers to, with that run's tests, decisions and stalls, built from its event log ([factory/trail.py](factory/trail.py)), and its plan as `docs/specs/<run id>.spec.md`. How to run it: [INSTRUCTION.md](INSTRUCTION.md). Inside detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 1. How the factory works

| # | Station | Who | Output |
|---|---|---|---|
| 1 | Intake + stack | Code (a model only when no stack profile fits) | A working copy (the original is never edited), dependencies installed, database started, the existing tests run once as the baseline |
| 2 | Analyst | Code, plus one summary call | `CONTEXT.md` and `RULES.md` (house rules from `rules/` plus the repo's own) |
| 3 | Manager | Model | Up to 3 ordered features, up to 5 questions, and its stated assumptions. It sees excerpts of the source files the problem names ([factory/code_sources.py](factory/code_sources.py)) and checks the problem against the code |
| 4 | Planner | Model | Acceptance criteria and up to 6 tasks for one feature |
| 5 | Test Writer | Model | Visible tests plus hold-out tests, committed before any code |
| 6 | Coder | Aider | Changes the source only, never tests |
| 7 | Checks | Code | Tests read from JUnit XML, lint, build, secrets, house standards, security, destructive operations, hold-out tests |
| 8 | Reviewer | Model | Approves, or sends back required changes |
| 9 | Delivery | Code | Green commit, branch updated, trail written; optional push, pull request, merge and deploy; a browser click-through at the end |

Stations 4 to 8 repeat for each feature, on top of the last green commit, for up to 5 fix loops. A feature that cannot go green is reset and the next one starts. A feature that needs a failed one is skipped and the report says why. Failed or partial features get one retry at the end if time is left, and a skipped feature runs then if what it needs was built. Change requests (the run page or `factory change`) are planned into the same run and branch between features.

Every model call goes through one LiteLLM proxy and one of four aliases: `planner`, `reviewer`, `cheap`, `coder`. The shipped [litellm.yaml](litellm.yaml) maps the planner, cheap and coder aliases to DeepSeek V4.1 Flash and the reviewer alias to Kimi K3.1 Pro, all on OpenRouter, with a free OpenRouter model and then the Team AIFWD endpoint as fallbacks. The factory rewrites `status.md` every 3 minutes and reports to the Factory Floor every minute.

## 2. How it tested its own work

Each gate is in the code. A gate that finds a problem reverts to the last green commit and sends the finding back to the Coder.

- **No acceptance criterion is dropped silently.** When the plan leaves one out without a reason, the Planner is asked once more. One that is still missing is named in the report.
- **Tests first, failing for the right reason.** New tests must fail before any code exists, because the feature is missing, not because the test is broken. Otherwise the Test Writer tries again, 3 attempts in all.
- **The test runner alone decides green.** The Verifier reads the JUnit XML. A crash, a timeout, a missing or unreadable report, a suite that fails to load, or zero tests is never green.
- **The baseline is protected.** Every test that passed before the run must still pass. A regression is reverted; when the change is otherwise complete, the tests run once more first, so a flaky test does not cost the work.
- **Hold-out tests.** These are written together with the visible tests but kept outside the repo while the Coder works. They run once the visible tests are green, and the Coder hears only the names of the ones that fail.
- **Protected files.** Tests, test config, saved plans (`*.spec.md`) and added skip markers are off limits to the Coder. A change to any of them is reverted. So is a source file at a path that git ignores: it would pass here and be missing from the delivered branch.
- **Lint and build** run in the loop when the repo has them. A check that already failed on the original code is dropped at the start, so it cannot fail every loop. A failed build at the end turns `full_green` into `partial`. TypeScript compile errors are fixed inside the Coder's session.
- **Secrets scan** of every added line before each commit, using built-in patterns plus `gitleaks` if it is installed. A hit is never waived.
- **Security gate.** `semgrep` runs on added lines, and `pip-audit` or `npm audit` on added dependencies, when those tools are installed. A repeat hit is waived but blocks an automatic merge.
- **House standards scan.** This checks the rules in `rules/`: login with Potato, and Sunset UI when the repo lists that package.
- **Destructive-operation guard.** Dropping a table, truncating, deleting without a WHERE clause and similar code is blocked before anything runs it. Database URLs and cloud credentials are removed from the environment at run start.
- **Reviewer** checks each diff against [checklists/standards.md](checklists/standards.md) and `rules/`. A rejection must cite a checklist item, a security problem or an acceptance criterion. It reads source before tests; when a change is too long to read whole, the report says so and the run is not merged automatically.
- **Browser check.** At the end the app is started and up to 5 pages are opened in a real browser. It fails a page on an HTTP error, a page error or a blank page. It reports, and does not change the verdict.
- **Pristine check.** If the original repo changed during the run, the verdict is `error`.

## 3. The decisions it made, and why

- **A fixed pipeline in code; models only write plans, tests, code and reviews.** The order is predictable and a run can be resumed.
- **The JUnit report decides green, not console text or a model.** A model can say "looks fine" about code that fails.
- **One proxy, four aliases.** Swapping models is a one-file edit. Every alias runs on OpenRouter; the fallbacks are its free model, which logs inputs, and then the Team AIFWD endpoint. Take the free one out of `litellm.yaml` before running private code.
- **At most 3 features per problem, and the Manager sees source excerpts.** Asked to change one default view, it once planned six features, including a migration (run 20261212-125359).
- **The Manager checks the problem against the code.** When they disagree it asks once, with a quote from the source, and stops as `needs_input` if nobody answers.
- **A Reviewer rejection needs a cited reason, and the Reviewer can reject at most twice.** In trials its demands were sometimes wrong or about the factory's own test files, and it blocked green work. After 2 rejections, green work ships and the open points go in the report.
- **A loop that repeats the same failure 3 times is stopped.** Loops spent on one failure cost time and fixed nothing.
- **A change request retires only the tests it names**, backed by a word-for-word quote, in its own `factory: retire` commit. Earlier tests stay protected, and every retirement can be audited.
- **Questions are bounded.** Only blocking questions wait, for at most 120 seconds. After that the Manager's assumption is used and the report says so.
- **A person decides to ship.** Push, merge and deploy are off by default. Merge needs a full-green verdict, an approving Reviewer, no failed build, no waived secrets, standards or security hits, and a change short enough for the Reviewer to see whole.
- **A person can approve the plan before anything is built.** With `approval = "required"` the run posts its plan as `spec.md` and waits. No answer is never a yes: the run stops as `needs_input` and can be resumed. An approval counts only for the exact plan that was read.
- **The plan is saved in the repo it changes.** Run folders stay on one machine, so the next run could not see why something was built. The plan is now the first commit of a run, the end of the run adds the result, and the next Manager reads the newest ones. It keeps the request's own words, so check it before using a public repo.
- **The size of a run sets planning and time, never the checks.** `--size fix` skips the approval and builds one feature; when the plan needs more, the run stops and says so instead of squeezing the work into one. The report shows the size above the approval line.
- **No edits after Start.** People may watch, answer questions, approve or send back the plan, stop, resume and send change requests, nothing else.

## 4. Where it got stuck, and what we did

From trial runs, each fixed in the commit named:

- **A guessed test command ran 0 of 110 tests and was accepted** (run 20261212-000305). An empty baseline is now rejected when the repo has test files (`9237c6b`).
- **The Coder and the tests pulled against each other.** A new test passed only by breaking 12 old tests that expected a different link order (run 20261212-005002), and in another run every loop was reverted because an old test pinned the old order (run 20261211-215348). The old tests now win unless the problem replaces that behaviour, and tests the change replaces can be retired mid-loop with a quote (`e4198ff`, `867a7d1`).
- **Correct tests were rejected** because node:test reported the wrapper, not the real error (run 20261211-222201). The error type is now read from the cause line (`4af78ab`, `be0ffa2`).
- **The Coder never saw the real build error.** Each check overwrote the feedback, and the Vite error was cut off (run 20261212-001927). Findings are now kept together, with the error first (`54cb452`).
- **Rate limits and oversized requests.** Groq's free tier rejected the Manager's ~12k-token requests, and Aider waited out its whole timeout on provider errors. Models were moved, and the Coder now stops at the first provider error, waits 60 seconds, and gives up after 3 (`33cbc71`, `79d36d3`).
- **The database would not start** because a port was taken by the operator's own containers (run 20261212-113937). Half-started containers are now removed, and the operator is asked to retry or continue (`bc1f481`, `1c1cfa5`).
- **Windows.** Process trees outlived their timeouts and CRLF checkouts broke diffs. Whole trees are now killed, and clones use `core.autocrlf=false` (`ba65b86`, `84c0fc8`).

Known limits:

- Trial runs used Python (pytest) and TypeScript (Jest, Vitest, node:test) repos. The Java, Go, .NET, Rust and Ruby profiles are covered by unit tests only.
- The factory has only been run on Windows 11. The macOS and Linux paths were read, not run.
- The Reviewer is a model and can be wrong; the cap stops it blocking green work. Hold-out tests share the Test Writer's reading of the problem, so they catch gaps in the tests, not a misread requirement.
- Time budgets are checked between steps, so a feature can overrun by one coder call or one test run.
- One run at a time. A run cannot be resumed until the Manager has produced its features.
- The security gate needs `semgrep`, `pip-audit` or `npm`, which the factory does not install. Without them it logs `security_skipped`.
