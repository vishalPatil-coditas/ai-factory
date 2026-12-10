# Factory v2: build status and how to continue

Branch: `feature/v2`. It is not merged to `main` yet.
Design: [docs/superpowers/specs/2026-12-10-buildathon-factory-v2-design.md](superpowers/specs/2026-12-10-buildathon-factory-v2-design.md).
Plan, with 17 tasks: [docs/superpowers/plans/2026-12-10-buildathon-factory-v2.md](superpowers/plans/2026-12-10-buildathon-factory-v2.md).
Build log (every review result, every ruling and every deferred finding): [docs/superpowers/progress/2026-12-10-v2-ledger.md](superpowers/progress/2026-12-10-v2-ledger.md).

## What v2 adds to the trial factory

- **Any language.** Stack profiles cover pytest, Jest, Vitest, Maven, Gradle, Go, .NET, Cargo and RSpec. The factory detects the stack, falls back to an LLM-proposed profile, and as a last resort asks the operator for the test command.
- **Problem to features.** A Manager agent splits a problem statement into up to 8 features. Each feature runs the full pipeline: tests, code, verify, review and commit. Earlier features' tests become protected.
- **Hold-out tests.** The Coder never sees them. They are checked only once the visible tests are green.
- **Safety checks.** A secrets scan runs before commits. The Reviewer can reject a feature at most once.
- **Status report.** A slide-20 status block is written every few minutes, computed from the run itself.
- **Control screen.** A Coditas-branded screen (`factory ui`) lets you paste a problem and a repo URL, then start, watch, answer questions, stop and resume.
- **Delivery.** Results land in three places: the run copy, a `factory/<run_id>` branch in the given repo, and an optional push.

## Task status

| # | Task | Status |
|---|---|---|
| 1 | Settings, stack profiles, atomic writes | merged |
| 2 | Profile-driven Verifier (any JUnit runner, compile-crash rule) | merged |
| 3 | Secrets scan | merged |
| 4 | Manager agent | merged |
| 5 | Questions channel | merged |
| 6 | Intake (URL or path) and delivery branch | merged |
| 7 | Language-neutral Analyst and Test Writer (with hold-out files) | merged |
| 8 | Stack resolution, install, baseline, and the process-tree runner (`factory/proc.py`) | merged |
| 9+10 | Per-feature pipeline `run_feature` with hold-out tests (`factory/orchestrator.py`) | merged |
| 11 | Run loop, state, resume, delivery, CLI `run`/`resume` (`factory/runner.py`, `factory/state.py`) | merged |
| 12 | Status report (slide 20) | merged |
| 13 | Control screen API and job manager (`factory/ui_server.py`) | merged |
| 14 | Control screen front end (`ui/`) | merged |
| 15a | Eval assets: TypeScript practice repo `evals/repos/ts-shop`, TS requests 11/12, 3-feature TinyDB problem 05, validator | merged |
| 15b | Eval scoring for any stack, `factory setup` for ts-shop | merged (its review is part of the final review) |
| 16 | Docs: README, Saturday guide, `rules/README.md` | merged |
| 17 | End-to-end runs on free models | to do |

The latest full suite on the merged branch passed: 499 tests (before Tasks 14 and 9+10 merged; a new run is due).

## How to continue

1. Run `git checkout feature/v2`, then `uv sync`. Running the tests needs `uv run pytest -q`, which takes about 12-20 minutes on Windows.
2. The next task is the first one not marked merged above. Its full requirements are in the plan under "### Task N". The tests to write are named there.
3. **Final whole-branch review** (in progress), then one fix wave, then Task 17 (reduced: TS eval 11 + problem 05 driven from the control screen with Stop/Resume). Architecture: [ARCHITECTURE.md](ARCHITECTURE.md). Mac setup and check: the Saturday guide, "Running on a Mac".
4. Before merging to `main`, do a whole-branch review and a Task 17 run.

## Saturday-relevant follow-ups (from reviews; not yet done)

- **Windows test command.** `--test-cmd` with a quote in the middle of a word (`--reporters="a b"`) splits wrongly on Windows; put such commands in the stack profile instead.
- **Push after failed delivery.** If the delivery branch could not be created, the push is still attempted and fails noisily; the report names the real error.
- **Mac Stop.** On macOS/Linux, Stop and Ctrl+C may leave the coder or a test run alive (each runs in its own session). Being fixed in the final fix wave; until then use the `pkill` workaround in the guide.
- **Logo.** The control screen has a placeholder logo square because no logo file is in the repo.

All the smaller deferred findings, per task, are in the build log (lines starting `Task N: minor (deferred)`).
