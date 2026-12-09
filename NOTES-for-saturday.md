# Notes for Saturday

`factory.toml` has `coder = "aider"` (the trial default). The code for the OpenHands coder is kept and unit-tested
(`factory/coders/openhands_coder.py`, `openhands_worker.py`); switch with `coder = "openhands"`.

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
# 2. proxy (needs GROQ_API_KEY in .env; copy .env.example first). Keep it running in a second terminal.
uv tool install "litellm[proxy]"
uv run factory proxy
# 3. in another terminal: clone and test TinyDB v4.9.0
uv run factory setup
# 4. run OpenHandsCoder on the Table.pluck task in a throwaway copy
uv run python -c "from pathlib import Path; from factory.config import load_settings; from factory.coders.openhands_coder import OpenHandsCoder; from factory.events import RunLog; from factory.schemas import Plan, Task; from factory.workspace import create_run; import subprocess; s = load_settings(Path('factory.toml')); rp = create_run(s.target_repo, s.runs_root, 'oh-mac'); t = Task(id='t1', description=\"Add a method Table.pluck(field) to tinydb/table.py returning a list of the field's values across all documents, skipping documents without it\", files=['tinydb/table.py']); p = Plan(summary='Add Table.pluck(field)', acceptance_criteria=['pluck returns the values of the field', 'documents without the field are skipped'], tasks=[t], test_plan=[], assumptions=[]); r = OpenHandsCoder(s, RunLog(rp.events)).run(t, p, rp.repo, None); print(r); print(subprocess.run(['git', 'diff', '--stat'], cwd=rp.repo, capture_output=True, text=True).stdout)"
```

Expected: `CoderResult(ok=True, timed_out=False, ...)` and `tinydb/table.py` in the diff stat. On macOS the terminal tool
uses tmux if installed (`brew install tmux`), otherwise a subprocess backend. If it fails, `tail` of the log is in the printed
`log_tail` and in `runs_root/oh-mac/events.jsonl`. The `runs_root` default is a Windows path; edit it in `factory.toml` first.

## Trial observations

First real end-to-end run (Table.pluck smoke request, coder = aider, run `20261209-214309-smoke-pluck`): `full_green` in 1 fix loop, 4/4 new tests, 223 tests green, reviewer approved, wall time 2m 1s.

- No malformed-JSON retries: analyst, planner, test writer and reviewer each needed exactly one call (4 logged LLM calls, 11,890 tokens in total).
- No 429s and no fallbacks seen on Groq (planner/reviewer/cheap) during this run; Groq latency was 0.5-3.3 s per call.
- The Test Writer produced one test file with 4 valid tests on the first attempt (no repair round).
- The coder (aider via the OpenRouter free Nemotron alias) made exactly 1 coder call and edited `tinydb/table.py` correctly on the first loop (aider reported 10k tokens sent, 1.5k received). Coder tokens go straight through the proxy and are not logged as `llm_call` events, so the report's token total and the status page undercount them.
- OpenRouter free tier is limited to 50 requests/day; one run used a small fraction, but several fix loops with multi-task plans will add up. The planner only needs a request that touches a single file for this to stay cheap.
- On Windows the reporter subprocess shows up as two processes (the venv python launcher plus the real python child), so it is stopped with a process-tree kill (`taskkill /T`).
