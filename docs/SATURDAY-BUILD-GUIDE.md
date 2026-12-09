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
