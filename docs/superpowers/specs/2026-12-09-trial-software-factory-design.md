# Trial Software Factory — Design

Date: 2026-12-09
Source plan: [AIFwd Buildathon — Software Factory Team Plan](https://claude.ai/artifact/X5TVweJsS1LpHKsr55Jb9P)

## Intent

A practice version of the software factory the team will build on site at the AIFwd Buildathon on Saturday 12 December 2026. It is a trial run, not the submission. Its job is to surface, before Saturday, where the pipeline and the open models break, so the team walks in with tested prompts, schemas, a known-good tool setup and a tested fallback.

The event's scoring puts "all tests passing on unseen feature requests" far above everything else, so the trial measures exactly that: given a feature request on a codebase, does the factory end with a green test suite, including tests it never saw?

## Goals

1. One command takes a feature request (a markdown file) and a target repo and runs the full 7-agent pipeline from the team plan end to end, unattended.
2. The factory runs only on open models through one OpenAI-compatible endpoint (LiteLLM proxy in front of Groq). No Claude calls at runtime.
3. The fix loop, git checkpoint on every green state, and revert-to-green all work.
4. An eval run executes 4 practice feature requests from a clean checkout and scores each against held-out acceptance tests the factory never sees (mimicking the judges' hidden tests), plus tokens, time and fix-loop count.
5. The Coder sits behind an adapter so Aider can replace OpenHands by changing one setting, and both are exercised at least once. OpenHands on native Windows is time-boxed to about 2 hours of build effort: if it has not completed one full run by then, Aider becomes the default Coder and the OpenHands failure is written up in `NOTES-for-saturday.md` (recommendation for Saturday: run OpenHands on Linux or Codespaces).
6. A short `NOTES-for-saturday.md` captures what failed and what fixed it.

## Non-goals

- Docker sandboxing. Isolation is a throwaway git working copy per run.
- A polished UI. A single auto-refreshing HTML page reading `status.json` is enough.
- Support for languages other than Python, or test runners other than pytest. (Keep the test command configurable so it is not hard-coded.)
- Langfuse or other tracing services. A JSONL run log is enough.
- Pushing to GitHub. The repo is local unless the team asks.

## Anti-goals (failure even if it "works")

- Tests pass because the Coder edited, deleted, skipped or weakened existing tests.
- Any runtime model call that does not go through the LiteLLM proxy (this would break the "swap models by config" rule for Saturday).
- The Groq API key ending up in git or in a log file.
- The factory modifying the practice repo's original clone instead of a throwaway copy.

## Constraints

- Machine: Windows 11, no Docker, no system Python. uv 0.12, git, ripgrep, Node 24 available. Python 3.12 is installed through uv (OpenHands SDK needs >= 3.12).
- Models (Groq, verified available 2026-12-09, all 131k context):
  - `openai/gpt-oss-120b` — Planner, Test Writer, Coder
  - `qwen/qwen3.8-27b` — Standards Reviewer (different family from the Coder, per the team plan)
  - `openai/gpt-oss-20b` — Analyst summary, Reporter, error summaries
- Update 2026-12-09 (user decision, no paid tiers): Groq's free tier caps every model at 8,000 tokens per minute, too small for Coder requests on TinyDB (`table.py` alone is ~7.5k tokens). The `coder` alias therefore uses OpenRouter's free `nvidia/nemotron-3-ultra-550b-a55b:free` (no tokens-per-minute cap; 20 requests/minute, 50 requests/day), while `planner`, `reviewer` and `cheap` stay on Groq free. LiteLLM falls back across the two providers on rate-limit errors. `OPENROUTER_API_KEY` is handled exactly like `GROQ_API_KEY` (proxy only, never logged).
- Groq free-tier rate limits are tight; the proxy must retry with backoff on 429s and the run log must record them.
- The Groq key lives only in `.env` (git-ignored). The user should rotate it after the trial because it was pasted into a chat.
- Practice target: [TinyDB](https://github.com/msiemens/tinydb) at tag `v4.9.0` (pure Python, MIT, pytest).

## Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| 1. OpenHands Software Agent SDK as the Coder, local workspace (no Docker) | Rehearses Saturday's plan exactly. Native Windows is not documented; PowerShell backend has open bugs (non-ASCII corruption #7235, close() deadlock #6469). | **Picked by the user.** |
| 2. Aider as the Coder (`--message`, `--yes-always`, `--test-cmd`) | Text-diff edits are robust with open models; Windows installer. Less step-level control; not the Saturday plan's tool. | Kept as the swap-in fallback behind the adapter. |
| 3. Hand-written Coder loop (~200 lines, 4 tools) | Full control, no dependency. Contradicts "clone, don't rebuild"; time spent on an unscored part. | Rejected. |

## Architecture

A deterministic Python orchestrator moves work through seven agents in fixed order. Only the Verifier (a script, not an LLM) decides pass or fail.

```
feature request (.md)
      |
  [1 Codebase Analyst] --> CONTEXT.md (cached per repo commit)
      |
  [2 Planner] --> plan.json (validated by Pydantic)
      |
  [3 Test Writer] --> new failing tests for the acceptance criteria
      |
  [4 Coder] <------------------------------+
      |                                    |  error summary (cap 5 loops)
  [5 Verifier] -- fail ------------------->+
      | pass -> git commit (green checkpoint)
  [6 Standards Reviewer] -- changes requested --> back to Coder (counts as a loop)
      | approve
  final report

  [7 Reporter] runs as its own background process, writing status.json on a timer
```

### The agents

| Agent | Input | Output | Notes |
|---|---|---|---|
| Codebase Analyst | repo path | `CONTEXT.md`: repo map, test command, conventions | Deterministic tools first (`git ls-files`, ripgrep, a Python `ast` symbol index instead of ctags, which is not installed), then one `gpt-oss-20b` summary. Cached by repo HEAD hash. |
| Planner | request + CONTEXT.md | `plan.json`: summary, acceptance criteria, files to touch, tasks, test plan, assumptions | Fixed Pydantic schema; on invalid JSON, retry with the validation error (max 3). Writes assumptions instead of asking questions. |
| Test Writer | plan.json + relevant files | new test file(s) only | Must not modify existing test files. Its tests should fail before the Coder runs (checked by the Verifier; tests that already pass are logged as a warning, not an error). |
| Coder | one task from plan.json + error summary from last loop | file edits in the working copy | `CoderAdapter` interface with two implementations: `OpenHandsCoder` (default) and `AiderCoder`. Selected by `CODER=openhands|aider` in config. |
| Verifier | working copy | pass/fail, pass/fail counts, error output | Pure script: runs the test command (pytest), plus `ruff check` if configured. Enforces the protected-files rule below via `git diff` against the "tests" commit. |
| Standards Reviewer | diff + checklist | approve, or a list of required changes | Uses `qwen3.8-27b`. Checklist is a placeholder markdown file (type hints, docstrings on public functions, no stray prints, tests for new behaviour, follows existing style) that gets replaced by the event's skills pack on Saturday. |
| Reporter | run event log | `status.json`, final `report.md` | Separate background process on a configurable timer (default 60 s), so a stuck pipeline still reports. Simulates the event's status triggers, whose format is unknown. |

### Control flow and safety nets

- Each run works in a fresh copy: `git clone` (local, from the pristine practice clone) into `C:\Gen AI\factory-runs\<run-id>\repo\`. A baseline commit marks the start.
- After the Verifier passes, the orchestrator commits (`factory: green after <step>`).
- If a loop leaves the passing-test count lower than the last green commit, revert to that commit before the next attempt.
- Cap: 5 fix loops per run (configurable). On hitting the cap, the final state is the last green commit and the report says so.
- Time budget per stage (configurable); exceeding it is logged and reported, then the run continues to the next stage or stops at the last green state.
- Every model call goes through LiteLLM proxy at `http://localhost:4000` using model aliases (`planner`, `coder`, `reviewer`, `cheap`) defined in `litellm.yaml`. Swapping Groq for the event's models is a change to that file only. OpenHands and Aider are also pointed at the proxy.

### What "green" means and when the Verifier runs

- **Baseline commit** is taken before the Test Writer runs. The pre-existing suite must pass at baseline (checked once; if it does not, the run stops and reports).
- **Test Writer validation:** its tests must collect and import cleanly, and must fail before the Coder runs. Collection or import errors trigger a Test Writer repair, at most 2 attempts. Validated tests are then committed as the "tests" commit and frozen.
- **Update 2026-12-09 (user decision after the first eval run):** generated tests can be wrong (the first eval's Test Writer passed a `MemoryStorage()` instance where TinyDB expects the class, so all 7 tests failed in their own setup and the Coder could never pass them). Two safeguards:
  - **Fails for the right reason:** during Test Writer validation every new test must fail because the feature is missing: `AttributeError`, `ImportError`/`ModuleNotFoundError`, `NameError`, `NotImplementedError`, `AssertionError`, pytest's "DID NOT RAISE", or a `TypeError` about the call signature (unexpected keyword argument, wrong number of positional arguments, missing required argument). Any other failure counts as a broken test and is sent back to the Test Writer as repair feedback (within the existing 2 repairs).
  - **One mid-run revision:** if after 2 fix loops the pre-existing suite is green but no new test passes, the Test Writer sees its tests, their failures and the Coder's diff, and may rewrite its own `test_factory_*` files once. The revised tests are validated, committed as "factory: tests revised" and become the new protected base. Pre-existing tests stay fully protected; the hidden acceptance tests still decide the eval score.
  - The Coder timeout drops from 900 s to 300 s so a stalled free provider costs at most 5 minutes per task.
- **Protected files:** the Coder may not modify, delete or add to any test file (pre-existing or Test Writer's), `conftest.py`, or pytest config in `pyproject.toml`/`setup.cfg`/`pytest.ini`/`tox.ini`. The Verifier also rejects new `skip`/`xfail` markers in the diff. Violations are reverted and counted as a failed loop.
- **One loop** = the Coder working through all tasks in plan.json in sequence, then one Verifier run. The 5-loop cap counts these.
- **Checkpoint (green) commit:** made when the full pre-existing suite passes and the number of passing new tests is at least the best so far. **Full green** = all tests pass, which ends the loop early.
- **Revert rule:** if a loop breaks any pre-existing test or lowers the new-test pass count, the working copy resets to the last checkpoint (or the "tests" commit before the first checkpoint) before the next loop.
- If new tests still fail at the cap while the pre-existing suite is green, the final state is the last checkpoint, and the report lists the failing new tests. The hidden acceptance tests decide the eval score either way.

### Isolation (enforced cheaply, not sandboxed)

- Run directories live outside this repo, in `C:\Gen AI\factory-runs\<run-id>\`, so `evals/hidden_tests/` and `.env` are not under the Coder's working tree. (The Coder's shell can still reach them on purpose; without Docker this is a guard against accidents, not a sandbox.)
- Only the LiteLLM proxy process gets the Groq key. Agents, OpenHands and Aider talk to the proxy with a dummy key, so the real key never appears in their environment or logs.
- The working copy has its `origin` remote removed after cloning.
- The orchestrator records the pristine clone's HEAD and `git status` before and after each run and fails loudly if either changed.

### Rate limits

LiteLLM retries 429s with exponential backoff (up to 5 tries). Runs that end because of rate limits are labelled `infra` in the eval table and counted separately from factory failures.

### Run artefacts

```
C:\Gen AI\factory-runs\<run-id>\
  repo/            throwaway working copy
  request.md
  CONTEXT.md
  plan.json
  events.jsonl     one line per step: agent, model, tokens, latency, result, errors
  status.json      written by the Reporter
  report.md        final summary: outcome, tests, loops, tokens, time, assumptions
```

## Evals

- `evals/requests/` holds 4 feature requests for TinyDB of rising difficulty (one trivial, two medium, one that touches several modules).
- `evals/hidden_tests/` holds acceptance tests for each request, written by the team (or with Claude Code while building the trial), never shown to the factory.
- `factory eval` runs each request from a clean copy, then copies in the hidden tests and runs the full suite. Output: a table of request, factory verdict, hidden-test pass rate, existing-suite pass rate, loops, tokens, wall time.
- Eval results are the main input to `NOTES-for-saturday.md`.

## Repo layout (this folder)

```
ai-factory/
  factory/           Python package: orchestrator, agents, coder adapters, verifier, reporter, schemas
  prompts/           one prompt file per LLM agent
  checklists/        standards checklist (placeholder)
  evals/requests/, evals/hidden_tests/
  ui/index.html      auto-refreshing status page
  litellm.yaml
  .env.example       variable names only
  pyproject.toml     uv-managed, Python 3.12
  workspace/         pristine practice clone (git-ignored)
  (runs go to C:\Gen AI\factory-runs\, outside this repo)
  NOTES-for-saturday.md
```

CLI: `uv run factory run --repo workspace/tinydb --request evals/requests/01-*.md` and `uv run factory eval`.

## Decided by the user

- This is a trial run, not the submission.
- Models via Groq (key provided).
- Practice target is a small Python project.
- Coder is the OpenHands SDK (approach 1), with Aider as fallback.
- OpenHands on Windows is time-boxed to about 2 hours; after that, Aider becomes the default.

## Calls made by the designer (open to correction)

- TinyDB v4.9.0 as the practice repo.
- Model-to-agent mapping above.
- Isolation by throwaway git copy instead of Docker.
- Python `ast` index instead of ctags.
- Reporter timer 60 s, fix-loop cap 5.
- Status page as one static HTML file rather than Streamlit.
- Test Writer tests frozen after validation; Coder never edits tests (see "What green means").
- Cheap isolation: runs outside the repo, key only in the proxy, no origin remote.
- Rate-limit failures labelled `infra`, not counted as factory failures.
- Local git repo only; commits use `--no-verify` and carry no attribution trailers.

## Left to the builder

- Exact prompt wording and Pydantic field names.
- How the OpenHands agent is configured (tool set, max iterations) and how `LiteLLM proxy` model names are passed to it.
- The content of the 4 eval requests and their hidden tests.
- Error-summary format fed back to the Coder.
- Whether the orchestrator is sync or async.
