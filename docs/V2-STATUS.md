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
| 17 | End-to-end runs on free models | done, reduced (TS eval 11: full_green 7/7; problem 05 from the control screen: split, Stop and Resume worked, feature 1 partial when the free quota ran out). Results in `NOTES-for-saturday.md` |
| - | Final whole-branch review and fix wave (TS compile tests, a failing feature no longer ends the run, Stop on macOS, secret env scrub, partial feature drops its failing tests, 2-minute question timeout, Human input line) | merged |

Full suite on the finished branch: 691 tests pass (688 in the final full run, plus the 3 revision tests fixed and re-run after it).

## How to continue

1. Run `git checkout feature/v2` (or `main` once merged), then `uv sync`. The tests are `uv run pytest -q` (about 15-25 minutes on Windows).
2. All 17 tasks are done. What is left is operating it: the Mac check and dry runs in [SATURDAY-BUILD-GUIDE.md](SATURDAY-BUILD-GUIDE.md) ("Running on a Mac"), and the "Before Saturday" list in `NOTES-for-saturday.md`.
3. Architecture for the judges: [ARCHITECTURE.md](ARCHITECTURE.md).
4. Models: the organisers provide the keys on Saturday. Put them in `litellm.yaml` and run the 5-minute model check in `NOTES-for-saturday.md`.

## Saturday-relevant follow-ups (from reviews; not yet done)

- **Windows test command.** `--test-cmd` with a quote in the middle of a word (`--reporters="a b"`) splits wrongly on Windows; put such commands in the stack profile instead.
- **Push after failed delivery.** If the delivery branch could not be created, the push is still attempted and fails noisily; the report names the real error.
- **Mac Stop.** Fixed in code (SIGTERM, process-group kill, child-tree kill) but tested only with fakes: check it in the Mac check (`pgrep -fl aider` after Stop must be empty).
- **Free-model quota.** One 3-feature run used most of OpenRouter's 50 free requests a day. Ask the organisers for the coder model's context size and daily limit.
- **Logo.** The control screen has a placeholder logo square because no logo file is in the repo.

All the smaller deferred findings, per task, are in the build log (lines starting `Task N: minor (deferred)`).
