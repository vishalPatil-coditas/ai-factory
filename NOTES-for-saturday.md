> **Read the "Saturday with v2" section of [docs/SATURDAY-BUILD-GUIDE.md](docs/SATURDAY-BUILD-GUIDE.md) first.** Below, the v2 open questions and results come first; the rest of this file is the raw trial log (v1), kept for reference. It mentions the old trial commands and defaults.

# Notes for Saturday

## Before Saturday

Tick each line and write the result next to it.

- [ ] Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Everyone who may present it to the judges should be able to explain the two diagrams and the known limits (section 11).
- [ ] Read "Saturday with v2" in [docs/SATURDAY-BUILD-GUIDE.md](docs/SATURDAY-BUILD-GUIDE.md): the kickoff checklist, "At reveal" and "When stuck".
- [ ] Mac: do the install steps and the **Mac check** in the section "Running on a Mac" of the same guide (about 30 minutes plus the dry runs). Write what you saw under "v2 end-to-end results" below, including any process left running after Stop or Ctrl+C.
- [ ] Dry runs pass on the Mac: `01-pluck` (Python) and `11-ts-shipping` (TypeScript).
- [ ] Sunset UI registry token on the Mac: sign in at https://npm.therixai.com with a Coditas account, copy the personal token into `~/.npmrc` (home folder, never the project) as `//npm.therixai.com/:_authToken=<token>`. It lasts 30 days. Without it a web-UI problem cannot install `@coditas-ai/sunset-ui` (401).
- [ ] Coditas standards are in `rules/coditas-potato.md` and `rules/coditas-sunset-ui.md` (login with Potato, UI with Sunset UI); the automatic standards check is on by default (`standards_check` in `factory.toml`).
- [ ] Mac: `gh auth status` shows the account logged in with the `repo` and `workflow` scopes (the PR, merge and deploy steps use `gh`).
- [ ] Open questions below sent to the organisers (list is also in section 7 of the guide).
- [ ] Everyone who may operate the factory has started, stopped and resumed one run on the control screen, and sent one change request to a running run (the **Change request** box on the run page).
- [ ] Backup recording of a whole run made (the organisers ask for one), on the laptop and on a USB stick.
- [ ] A 4-minute pitch for the finals, rehearsed once.

## Open questions for the organisers (v2)

The factory delivers in three places and exports the status as a file, because we do not know how the organisers collect either. Ask these and write the answers here. The full list for kickoff is section 7 of the guide.

1. **How do they collect the code?** From a git URL, a local folder on our Mac, a zip, a merge into `main`? Today the factory leaves it as the run copy (`<runs folder>/<run id>/repo`), a local branch `factory/<run id>` in the repo we were given, and, with `--push`, a pushed branch of the same name. Answer: _open_.
2. **How do they collect the status report?** A file they read, an HTTP call, a message, something else? How often, and exact format (slide 20 is marked "Draft")? Today it is `status.md` every 180 s in the run folder, `latest-status.md` in the runs folder, and a copy at `status_export_path` if set. Pushing it somewhere is a small sender to add on the day. Answer: _open_.
3. **What are the free-model sources?** Endpoint, model names, keys, context sizes, rate limits, per team or shared. Needed to fill `litellm.yaml` (four aliases: `coder`, `planner`, `reviewer`, `cheap`). Answer: _the organisers provide the keys on the day._ Still ask: the coder model's **context size** (Aider sends 10-15k tokens per request, up to ~36k) and the **daily request limit** per team (one 3-feature run used most of OpenRouter's 50/day).
4. **Is changing a setting after the reveal "operating" or "editing code"?** (Budgets, a model name in `litellm.yaml`, the test command on a restart.) Answer: _open_.
5. **Do hidden tests need a running server** (HTTP checks, a browser)? The factory only runs the repo's own test command. Answer: _open_.
6. **Is the repo public or private, and may we push to it?** Partly answered by the agenda: "Fork the repo". We fork it, give the factory the fork's URL and turn on Actions in the fork (a new fork has them off). The factory clones with the Mac's own git; a private repo needs our GitHub account to have read access, and Push needs write access. If we may not push, how do they want the `factory/<run id>` branch handed over? Answer: _open_.
7. **May the factory open a PR, merge it and run their deploy?** With Push on, the factory opens a pull request (the run report is its description) and posts its review as a comment. Two more tick boxes, off unless we tick them: **Merge when checks pass** (squash merge, only when every feature is green, the Reviewer approved, the build and standards checks are clean and the repo's own CI passes; it never gets around a required human approval) and **Deploy after merge** (runs or watches their workflow with "deploy" in its name). Ask: may we merge into their main branch, and is there a deploy workflow we may run? Answer: _open_. Tested for real on a private sandbox repo on 10 Dec: PR, review comment, CI wait, merge, deploy (started by the merge and triggered by hand); a CI failure blocks the merge; a partial run opens a draft PR and never merges; Resume updates the same PR.

8. **How does the 3:30 change request arrive** (text on screen, a file, an issue in the repo)? Is pasting it into our factory's Change request box "operating" (we read it as yes, like answering a question)? Answer: _open_.
9. **Is a factory built before the day fine?** The agenda says the factory is built in the morning; ours was built beforehand and is adapted in the morning. Ask at check-in. Answer: _open_.

## v2 end-to-end results

Thursday 10 Dec, Windows, free models through the local proxy (coder: OpenRouter `nemotron-3-ultra` free; planner/reviewer/cheap: Groq). Task 17 was cut down to two real runs to save quota; `01-pluck` and `02-between-query` were not re-run (the trial scored them 14/14).

| run | result | notes |
|---|---|---|
| `factory setup` | TinyDB 219/219, ts-shop 10/10 | both practice repos ready |
| `11-ts-shipping` (first try) | 0 valid tests | **bug found:** a TypeScript test that imports a not-yet-written export failed to compile and was rejected as "wrong reason" 3 times. Fixed (jest suite errors are compile crashes; file-bound jest ids; colour codes stripped). |
| `11-ts-shipping` (after fix) | **full_green, hidden 7/7** | stack `node-jest` detected, 1 feature, 3 loops (the hold-out caught a missed edge case on loop 2), 48.5k tokens, 8.5 min, delivered to `factory/<run id>` |
| `05-multi-feature` from the control screen | stack, split, Stop, Resume all worked; feature 1 **partial** (4/24) | Manager split exactly the 3 expected features with no questions. Stop and Resume through the control screen worked (no processes left; resume restarted from `state.json`). Feature 1 ran out of its 40-min budget because the **OpenRouter free quota ran out** (64 `free-models-per-day` errors): 8 of 9 Aider calls timed out, and the Groq fallback rejects Aider-sized requests (8k tokens/min). Run stopped; not re-run (organisers provide keys on Saturday). |

What changed because of these runs:
- TypeScript tests now work end to end (see above).
- A partial feature now drops its own still-failing test files before delivery and lists them in the report, so the delivered suite stays green.
- A failing feature (provider error, bad JSON) no longer ends the run; the next feature starts.
- `question_timeout_s` is 120 s; the report and control screen show "Human input: …" (answers, resumes, defaults).

**Saturday model check (5 minutes, before the reveal):** put the organisers' endpoint and models in `litellm.yaml` (all four aliases, and delete or repoint the fallbacks), start `uv run factory proxy`, then `uv run factory eval --only 11-ts-shipping`. Watch the first `coder` event in the run's `events.jsonl`: `timed_out: true` or `RateLimitError` means the coder model is too slow, too small, or out of quota. Pick a model with at least 32k context for `coder`.

---

## Trial log (v1)


`factory.toml` has `coder = "aider"` (the trial default). The code for the OpenHands coder is kept (`factory/coders/openhands_coder.py`, `openhands_worker.py`); only the adapter
is unit-tested, the worker itself was not (it was exercised live on Windows only). Switch with `coder = "openhands"` or `--coder openhands`.

Models: `coder` -> OpenRouter free Nemotron (needs `OPENROUTER_API_KEY` in `.env`); `planner`, `reviewer`, `cheap` -> Groq free; LiteLLM falls back across the two providers (coder -> Groq gpt-oss-120b, others -> OpenRouter Nemotron).

## OpenHands on Windows

Result: the stack works end to end on Windows, but one live attempt (time-boxed to about 15 minutes) did not finish
the `Table.pluck` task. No file was changed. The blocker is the model quota, not Windows.

- Terminal backend: auto-detected `WindowsTerminal` (PowerShell backend). Terminal and file_editor tool calls ran fine.
  No non-ASCII or close() deadlock was seen. The worker bounds `conversation.close()` to 20 s and force-exits.
- Error 1 (fixed in the worker): `GroqException - property 'prompt_cache_key' is unsupported`. Fix:
  `LLM(..., capability_overrides={"supports_prompt_cache_key": False})`.
- Error 2 (not fixable here): `GroqException - Tool call validation failed ... attempted to call tool 'exec' which was
  not in request.tools` (`tool_use_failed`). gpt-oss-120b sometimes calls a tool named `exec`, which Groq rejects with a 400.
  It happened on 1 of 5 runs, on the first step.
- Error 3 (main blocker): `Request too large for model openai/gpt-oss-120b ... on tokens per minute (TPM): Limit 8000,
  Requested 8214` (later 9804). Groq's free tier caps one request at 8000 tokens. `tinydb/table.py` is 29 KB (about 7k tokens), so
  an agent that views the whole file overflows the limit. The proxy then retries 5 times with backoff and the run stalls.
  Tried: compact inline system prompt (stock one is about 3.3k tokens), `max_output_tokens=2048`,
  `max_message_chars=6000`, a summarizing condenser (14 events), and a prompt hint to use `view_range`. The agent still viewed the
  whole file and hit 9778 requested tokens.
- Recommendation: check OpenHands on macOS/Linux (below) and on the event's real models (higher token limits). With the free-tier
  8000 TPM limit, Aider (small repo map, targeted edit blocks) is the safer coder.

## OpenHands check on the Mac

```bash
# 1. install uv and the project
curl -LsSf https://astral.sh/uv/install.sh | sh
uv python install 3.12
uv sync
# 2. proxy: create .env first, with GROQ_API_KEY and OPENROUTER_API_KEY. Keep it running in a second terminal.
cp .env.example .env   # then edit .env
uv tool install "litellm[proxy]"
uv run factory proxy
# 3. in another terminal: clone and test TinyDB v4.9.0
uv run factory setup
# 4. run OpenHandsCoder on the Table.pluck task in a throwaway copy
uv run python -c "from pathlib import Path; from factory.config import load_settings; from factory.coders.openhands_coder import OpenHandsCoder; from factory.events import RunLog; from factory.schemas import Plan, Task; from factory.workspace import create_run; import subprocess; s = load_settings(Path('factory.toml')); rp = create_run(s.target_repo, s.runs_root, 'oh-mac'); t = Task(id='t1', description=\"Add a method Table.pluck(field) to tinydb/table.py returning a list of the field's values across all documents, skipping documents without it\", files=['tinydb/table.py']); p = Plan(summary='Add Table.pluck(field)', acceptance_criteria=['pluck returns the values of the field', 'documents without the field are skipped'], tasks=[t], test_plan=[], assumptions=[]); r = OpenHandsCoder(s, RunLog(rp.events)).run(t, p, rp.repo, None); print(r); print(subprocess.run(['git', 'diff', '--stat'], cwd=rp.repo, capture_output=True, text=True).stdout)"
```

Expected: `CoderResult(ok=True, timed_out=False, ...)` and `tinydb/table.py` in the diff stat. On macOS the terminal tool
uses tmux if installed (`brew install tmux`), otherwise a subprocess backend. If it fails, `tail` of the log is in the printed
`log_tail` and in `runs_root/oh-mac/events.jsonl`. `runs_root` now defaults to a sibling `../factory-runs` folder (override with `FACTORY_RUNS_ROOT`), so no edit is needed on the Mac.

## Trial observations

First real end-to-end run (Table.pluck smoke request, coder = aider, run `20261209-214309-smoke-pluck`): `full_green` in 1 fix loop, 4/4 new tests, 223 tests green, reviewer approved, wall time 2m 1s.

- No malformed-JSON retries: analyst, planner, test writer and reviewer each needed exactly one call (4 logged LLM calls, 11,890 tokens in total).
- No 429s and no fallbacks seen on Groq (planner/reviewer/cheap) during this run; Groq latency was 0.5-3.3 s per call.
- The Test Writer produced one test file with 4 valid tests on the first attempt (no repair round).
- The coder (aider via the OpenRouter free Nemotron alias) made exactly 1 coder call and edited `tinydb/table.py` correctly on the first loop (aider reported 10k tokens sent, 1.5k received). Coder tokens go straight through the proxy and are not logged as `llm_call` events, so the report's token total and the status page undercount them (fixed later: Aider tokens are now logged as `llm_call` events).
- OpenRouter free tier is limited to 50 requests/day; one run used a small fraction, but several fix loops with multi-task plans will add up. The planner only needs a request that touches a single file for this to stay cheap.
- On Windows the reporter subprocess shows up as two processes (the venv python launcher plus the real python child), so it is stopped with a process-tree kill (`taskkill /T`).

## Eval results (4 requests, 29/29 hidden tests)

Free models: coder = OpenRouter free Nemotron 3 Ultra via Aider; other agents = Groq free `gpt-oss-120b` / `qwen3.8-27b`.
Sources: `factory-runs/evals-20261210-001829.md` (01), `factory-runs/evals-20261210-072803.md` (02-04).

| Request | Verdict | Hidden tests | Loops | Wall time |
|---|---|---|---|---|
| 01-pluck | full_green | 7/7 | 2 | 23 min |
| 02-between-query | full_green | 7/7 | 5 | 9 min |
| 03-search-limit | full_green | 8/8 | 2 | 9 min |
| 04-read-only | partial | 7/7 | 3 | 44 min |

- The Reviewer, not the Coder, was the bottleneck: green by loop 1-2 everywhere; extra loops were Reviewer rejections (4 on 02). 04 was stopped by the 40-minute run budget (`partial`) with all hidden tests passing.
- The right-reason check caught broken Test Writer tests live on 01 (`MemoryStorage` instance vs class) and the repair worked.
- Free-model Coder latency up to about 5 min per call (04: 6 of 16 calls hit the 300 s timeout). Free providers can hang (504s).
- Fix wave after the first evals (38d798c..2216db2): sibling `runs_root` + `FACTORY_RUNS_ROOT`, proxy bound to 127.0.0.1, reviewer/revision errors non-fatal, 20k reviewer diff cap with marker, `run_budget_s = 2400`, `test/` and `testing/` protected, `coder_timeout_s = 300` and `test_timeout_s = 600`, unknown settings keys rejected, Aider tokens logged, `factory run` exit 2 on `no_progress` plus `--repo`, `OPENHANDS_*` worker limits, mid-run revision acceptance guards.
