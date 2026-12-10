> **Read the "Saturday with v2" section of [docs/SATURDAY-BUILD-GUIDE.md](docs/SATURDAY-BUILD-GUIDE.md) first.** Below, the v2 open questions and results come first; the rest of this file is the raw trial log (v1), kept for reference. It mentions the old trial commands and defaults.

# Notes for Saturday

## Before Saturday

Tick each line and write the result next to it.

- [ ] Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Everyone who may present it to the judges should be able to explain the two diagrams and the known limits (section 11).
- [ ] Read "Saturday with v2" in [docs/SATURDAY-BUILD-GUIDE.md](docs/SATURDAY-BUILD-GUIDE.md): the kickoff checklist, "At reveal" and "When stuck".
- [ ] Mac: do the install steps and the **Mac check** in the section "Running on a Mac" of the same guide (about 30 minutes plus the dry runs). Write what you saw under "v2 end-to-end results" below, including any process left running after Stop or Ctrl+C.
- [ ] Dry runs pass on the Mac: `01-pluck` (Python) and `11-ts-shipping` (TypeScript).
- [ ] Open questions below sent to the organisers (list is also in section 7 of the guide).
- [ ] Everyone who may operate the factory has started, stopped and resumed one run on the control screen.

## Open questions for the organisers (v2)

The factory delivers in three places and exports the status as a file, because we do not know how the organisers collect either. Ask these and write the answers here. The full list for kickoff is section 7 of the guide.

1. **How do they collect the code?** From a git URL, a local folder on our Mac, a zip, a merge into `main`? Today the factory leaves it as the run copy (`<runs folder>/<run id>/repo`), a local branch `factory/<run id>` in the repo we were given, and, with `--push`, a pushed branch of the same name. Answer: _open_.
2. **How do they collect the status report?** A file they read, an HTTP call, a message, something else? How often, and exact format (slide 20 is marked "Draft")? Today it is `status.md` every 180 s in the run folder, `latest-status.md` in the runs folder, and a copy at `status_export_path` if set. Pushing it somewhere is a small sender to add on the day. Answer: _open_.
3. **What are the free-model sources?** Endpoint, model names, keys, context sizes, rate limits, per team or shared. Needed to fill `litellm.yaml` (four aliases: `coder`, `planner`, `reviewer`, `cheap`). Answer: _open_.
4. **Is changing a setting after the reveal "operating" or "editing code"?** (Budgets, a model name in `litellm.yaml`, the test command on a restart.) Answer: _open_.
5. **Do hidden tests need a running server** (HTTP checks, a browser)? The factory only runs the repo's own test command. Answer: _open_.

## v2 end-to-end results

_To be filled in by Task 17: the practice runs on `11-ts-shipping`, `12-ts-cart-merge`, `01-pluck`, `02-between-query` and `05-multi-feature`, with verdict, hidden tests, loops, wall time and any problems found._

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
