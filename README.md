# ai-factory

A **trial** software factory: a Python CLI that runs a 7-agent coding pipeline (analyst, planner, test writer, coder, verifier, reviewer, reporter) through one LiteLLM proxy on free open models, practised against the TinyDB repo. It is **not** the Buildathon submission. The team rebuilds a factory on site; what carries over is in [docs/SATURDAY-BUILD-GUIDE.md](docs/SATURDAY-BUILD-GUIDE.md), which is the thing to read.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) and git. Python 3.12 (`uv python install 3.12`).
- A Groq API key and an OpenRouter API key (both free tiers).

## Setup

```
uv python install 3.12
uv tool install "litellm[proxy]"
uv tool install --python 3.12 aider-chat
uv sync
cp .env.example .env        # then set GROQ_API_KEY and OPENROUTER_API_KEY in .env
uv run factory setup        # clones TinyDB v4.9.0 into workspace/tinydb and runs its tests
```

**Rotate the Groq and OpenRouter keys before reuse:** they were pasted into a chat. Keep `.env` out of git and never paste it anywhere.

## Commands

```
uv run factory setup
uv run factory proxy
uv run factory run --request <request.md> [--coder openhands|aider] [--repo <path>]
uv run factory eval [--only 01-pluck 02-between-query ...]
uv run factory ui [--port 8765]
```

- `proxy` runs the LiteLLM proxy in the foreground on `127.0.0.1:4000`. **Keep it running in a second terminal** while you use `run` or `eval`.
- `run` runs the pipeline on one feature request. `--coder` and `--repo` override `factory.toml` for that run only.
- `eval` runs the requests in `evals/requests/`, copies in the hidden tests after each run and writes a results table.
- `ui` serves a status page at `http://127.0.0.1:8765/`.

## Where output goes

Run folders and reports go to a **sibling** folder `../factory-runs` (next to this repo), not inside it: `<run id>/` with `repo/`, `events.jsonl`, `status.json`, `report.md`; eval tables as `evals-<timestamp>.md`; `latest-status.json` for the UI. Override with the environment variable `FACTORY_RUNS_ROOT`. Other settings are in `factory.toml`.

## Model routing (`litellm.yaml`, proxy key `sk-factory-local`)

| Alias | Model | Fallback |
|---|---|---|
| `coder` | OpenRouter free `nvidia/nemotron-3-ultra-550b-a55b:free` | Groq `gpt-oss-120b` |
| `planner` (also the test writer) | Groq `gpt-oss-120b` | OpenRouter Nemotron |
| `reviewer` | Groq `qwen3.8-27b` | OpenRouter Nemotron |
| `cheap` (analyst summary) | Groq `gpt-oss-20b` | OpenRouter Nemotron |

The default coder is `aider` (set in `factory.toml`). OpenHands is available with `--coder openhands`.

## Exit codes of `factory run`

- `0`: `full_green` or `partial`
- `2`: `no_progress` (a warning is printed; nothing was delivered)
- `1`: any other verdict (`baseline_red`, `error`) or a failure to start

## Trial result

4 requests, 29/29 hidden tests passed (3 `full_green`, 1 `partial` stopped by the 40-minute run budget). Details and lessons are in the Saturday guide; the raw trial log is in [NOTES-for-saturday.md](NOTES-for-saturday.md).
