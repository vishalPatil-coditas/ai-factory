# ai-factory

Trial software factory: a Python CLI that runs a 7-agent coding pipeline on Groq open models through a LiteLLM proxy, practised against the TinyDB repo.

## Setup

```
uv python install 3.12
uv tool install "litellm[proxy]"
uv tool install --python 3.12 aider-chat
uv sync
cp .env.example .env        # then put your GROQ_API_KEY in .env
uv run factory setup        # clones TinyDB v4.9.0 into workspace/tinydb and runs its tests
uv run factory proxy        # foreground LiteLLM proxy on :4000 (Ctrl+C to stop)
```

Aliases served by the proxy (key `sk-factory-local`): `planner` and `coder` (gpt-oss-120b), `reviewer` (qwen3.8-27b), `cheap` (gpt-oss-20b).

Settings live in `factory.toml`; run output goes to `runs_root`, outside this repo.
