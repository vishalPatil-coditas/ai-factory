# ai-factory

A software factory built for a one-day software-factory event. You give it a **problem statement** and a **repo**. It splits the problem into features, builds each one with its own tests, and leaves the result as commits. After you press Start nobody edits the code. It runs on free models only, through one LiteLLM proxy.

Operating it on the day: read [docs/BUILD-GUIDE.md](docs/BUILD-GUIDE.md), section "Saturday with v2". How it is built: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What a run does

1. **Intake.** A git URL is cloned once into `workspace/<name>` (the pristine copy, never edited); `<name>` is the last two parts of the URL path joined with `-`, for example `acme-shop`. A local path is used as is; with `--ref`, the factory checks that ref out in the given repo (detached HEAD) and refuses if the working tree has uncommitted changes. The factory then works on a separate copy in the runs folder.
2. **Stack.** It detects the language and test runner from the repo (Python/pytest, Node/Jest or Vitest, Java Maven or Gradle, Go, .NET, Rust, Ruby/RSpec). Each stack is a profile in `factory/stacks.py`. If detection fails it asks for the test command on the screen; with questions off (`--no-questions`) it ends `stack_unknown` instead. Dependencies are installed and the existing tests run once as a baseline.
3. **Analyst.** Reads the file tree, a symbol index and the rules files, and writes `CONTEXT.md`.
4. **Manager.** Splits the problem into 1 to `max_features` ordered features (3 in `factory.toml`; a [size](#size-of-a-run) can set another limit). Besides the Analyst's context it gets excerpts of the source the problem names (`factory/code_sources.py`: names such as `viewMode` for "view mode", found with `git grep`; logged as `manager_inputs`) and only the title and "Applies when" line of each house standard, and it is told to plan the smallest change. It may ask up to 5 questions; you answer them on the screen. Only `blocking` questions pause the run, for at most `question_timeout_s` (default 120 s); the others use the Manager's stated assumption straight away. A blocking question left unanswered also falls back to its assumption.
   - **Plan approval** (off by default, ticked on the New run page): the run writes the plan to `spec.md` in the run folder and waits up to `approval_timeout_s` (30 minutes) for a person to approve it or ask for changes. Nothing is built before that. Asking for changes makes the Manager plan again, for at most `approval_max_rounds` plans. If nobody decides, the run stops as `needs_input`; approve the plan, then resume it. Plans of change requests sent later are approved the same way.
   - **The spec in the repo** (`spec_dir`, on by default): the plan is committed as `docs/specs/<run id>.spec.md` before the first feature, with the request quoted on top. The next run's Manager reads the newest ones. See [The spec of each run](#the-spec-of-each-run).
5. **Per feature**, in order, each on top of the last green commit:
   - **Planner**: a plan of up to 6 tasks.
   - **Test writer**: tests the coder can see, plus a **hold-out** file of edge-case tests the coder never sees. Both are checked to fail for the right reason before any code is written.
   - **Coder** (Aider by default, OpenHands optional): edits source only. It may not touch tests or test config.
   - **Verifier**: runs the test command and reads the **JUnit XML**. This is the only judge of green. No model decides pass or fail.
   - Hold-out tests run once the visible tests are green; the coder only gets the names of the ones that fail.
   - A **secrets scan** runs before every commit. A hit reverts the change. An optional **security gate** (semgrep on the added lines, pip-audit / npm audit on added dependencies) sends high-severity findings back to the Coder; missing tools are skipped and logged.
   - **Reviewer**: checks the diff against `checklists/standards.md` and `rules/`. It can reject at most twice per feature (`reviewer_max_rejections`), then green work ships with the open points in the report.
6. A feature that fails is reset to its last green commit and the next one continues. A feature that needs a failed one is skipped, with the reason in the report, and costs no model call. Failed or partial features get one retry at the end if budget remains; when that builds what a skipped feature needs, the skipped one runs too.
7. A **status report** (`status.md`, the shape on slide 20 of the organisers' deck) is rewritten every `status_interval_s` (default 180 s). Everything in it is computed from the run, never typed.

The Verifier, the secrets scan and the Reviewer are gates. The other steps (reporter, push, delivery, status export, browser check) are best-effort: if one fails, the failure is logged and the verdict does not change. Two end-of-run checks do change it: a failed build check turns `full_green` into `partial`, and a change to the original repo makes the verdict `error`.

## Prerequisites

- [uv](https://docs.astral.sh/uv/), git, Python 3.12 (`uv python install 3.12`).
- An OpenRouter key (`OPENROUTER_API_KEY`) in `.env`: every model runs on it. The Team AIFWD endpoint (`AIFWD_API_BASE`, `AIFWD_API_KEY`) is optional, the last fallback; see `.env.example`.
- The toolchain of the language you will build in (for example Node for TypeScript, a JDK and Maven for Java). The factory installs the project's dependencies but not the language itself.

## Setup (once per machine)

```
uv python install 3.12
uv tool install "litellm[proxy]"
uv tool install --python 3.12 aider-chat
uv sync
cp .env.example .env        # then put your keys in .env. Never commit it or paste it anywhere.
uv run factory setup
```

`factory setup` prepares the practice repos in `workspace/`: it clones TinyDB v4.9.0 and runs its tests, and it prepares `workspace/ts-shop`, the TypeScript practice repo used by the evals. It needs GitHub access, and Node for `ts-shop`.

## Quick start

Terminal 1, keep it running:

```
uv run factory proxy
```

Terminal 2, the control screen:

```
uv run factory ui
```

Open http://127.0.0.1:8765/. On **New run**: paste the problem statement (or load a `.md` file), enter the repo URL or local path, optionally a size, ref, stack and test command, then press **Start run**. The run page shows the status block, the features, the plan waiting for approval (**Approve** or **Request changes**), the questions (type answers, press **Send answers**), a live event tail, and the buttons **Stop**, **Resume** and **Open report**. A run keeps going if you close the browser. Only one run at a time.

The same thing from the command line:

```
uv run factory run --problem problem.md --repo https://github.com/org/project.git
uv run factory run --problem problem.md --repo ../some-local-repo --ref main --no-questions
uv run factory run --problem problem.md --repo ../some-local-repo --approval
uv run factory approve <run id>              # or: --change notes.md to ask for a different plan
uv run factory resume <run id>
```

`<run id>` is the run folder name under the runs folder (for example `20261212-143015-problem`); `run` prints it. For a run started on the screen it is the start time plus a slug of the problem's first line, and it is shown at the top of the run page. `resume` continues a stopped run from its last green commit. It keeps that run's overrides (`--push`, `--merge`, `--deploy`, `--team`, `--coder`, `--stack`, `--test-cmd`, `--no-questions`, `--approval`, `--size`, and the matching fields on the New run page), which are saved in `state.json` and re-applied. It gets a fresh `run_budget_s`. A run that stopped before the Manager produced its features cannot be resumed; start a new run.

## Commands

```
uv run factory setup
uv run factory proxy
uv run factory ui [--port 8765] [--host 127.0.0.1]
uv run factory run --problem FILE [--repo URL_OR_PATH] [--ref REF] [--stack NAME]
                   [--test-cmd "CMD"] [--coder openhands|aider] [--push]
                   [--merge] [--deploy] [--no-questions] [--approval [required|off]] [--run-id NAME] [--team NAME]
                   [--size fix|standard|large]
uv run factory resume RUN_ID
uv run factory change RUN_ID FILE
uv run factory approve RUN_ID [--change FILE] [--by NAME]
uv run factory eval [--only STEM ...]
uv run factory floor-mock [--port 8787] [--host 127.0.0.1] [--token [TEAM=]TOKEN ...]
```

| Command or flag | What it does |
|---|---|
| `proxy` | Runs the LiteLLM proxy in the foreground on `127.0.0.1:4100`. Keep it running while you use `run` or `eval`. |
| `ui` | Serves the control screen. `--host 0.0.0.0` shows it to other laptops; it has no login, so use it only on a trusted network (the command warns you). |
| `run` | Runs the whole flow on a problem statement. `--request` is an alias of `--problem`. Without `--repo` it uses `target_repo` from `factory.toml` (TinyDB). |
| `--test-cmd` | Overrides the stack's test command. Put `{junit}` where the JUnit report path goes, for example `--test-cmd "npx vitest run --reporter=junit --outputFile={junit}"`. |
| `--push` | Also push the result to the repo's URL (off by default). Works only when `--repo` is a URL; with a local path nothing is pushed. |
| `--merge` | Squash-merge the pull request when every gate and the repo's checks pass (off by default). Needs `--push`. |
| `--deploy` | Run the repo's deploy workflow after the merge (off by default). Needs `--merge`. |
| `--no-questions` | Do not wait for answers; use the Manager's assumptions. |
| `--approval` | Wait for a person to approve the plan before anything is built; `--approval off` switches it off for this run when `factory.toml` asks for it. It cannot be used with `--no-questions`. |
| `--size` | How much planning and time the run gets: `fix`, `standard` or `large`, see [Size of a run](#size-of-a-run). |
| `--team` | Team name in the status report (default: `team_name` in `factory.toml`). |
| `change` | Sends a change request (a text or markdown file) to a run. The run plans it between features and builds it as extra features on the same branch; a stopped run picks it up on `resume`. The run page has the same thing as the **Change request** box. |
| `approve` | Approves the plan a run is waiting on. With `--change FILE` it asks for a different plan instead. `--by` records a name; nothing checks it. A run that already stopped goes on with `resume`. |
| `floor-mock` | Runs a local stand-in for the buildathon's Factory Floor server, with a live page at `http://127.0.0.1:8787/`. See [Factory Floor](#factory-floor-live-screen). |
| `eval` | Runs the requests in `evals/requests/` and scores them with the hidden tests. Stems: `01-pluck`, `02-between-query`, `03-search-limit`, `04-read-only`, `05-multi-feature`, `11-ts-shipping`, `12-ts-cart-merge`. |

`--coder`, `--stack`, `--test-cmd`, `--push`, `--merge`, `--deploy`, `--no-questions`, `--approval`, `--size` and `--team` apply to that run only; `factory.toml` is not changed.

### Size of a run

One choice at the start (`--size`, or **Size** on the New run page) sets four things together:

| | `fix` | `standard` | `large` |
|---|---|---|---|
| Features at most | 1 | what `factory.toml` says (3) | 8 |
| Run budget | 1 hour | what `factory.toml` says (3 hours) | 6 hours |
| Budget per feature | 30 minutes | what `factory.toml` says (40 minutes) | 40 minutes |
| Plan approval | off | what `factory.toml` says | required |

The `fix` and `large` numbers are first guesses, to be set from trial runs (`factory/sizes.py`). A size beats `factory.toml`, and an explicit `--approval` beats the size. A resume keeps the size the run started with. `large` cannot be used with `--no-questions` unless you add `--approval off`.

A `fix` whose plan needs more than one feature stops as `needs_input` before anything is built, and names the features it found; start a new run with `--size standard`. A change request that needs more than one feature is not built in a `fix` run either.

The size never changes which checks run: secrets, the destructive-operation guard, hold-out tests, security and house standards are the same for all three. The plan page and `report.md` show the size, in the report right above the line that says whether a person approved the plan.

Exit codes of `run` and `resume`: `0` for `full_green` or `partial`, `2` for `no_progress` (nothing was delivered), `1` for anything else, `130` when you press Ctrl+C (the run stays resumable).

## Factory Floor (live screen)

During the buildathon every run reports itself to the organisers' Factory Floor screen, following their reporting guide:
- a `pipeline` message with the factory's stages at the start (the labels of the stage table in `factory/workflow.py`: Problem + repo, Intake + stack, Analyst, Manager, Planner, Test Writer, Coder, Verifier, ...);
- a `heartbeat` every `floor_interval_s` (60 s in `factory.toml`) with the stage, status, task progress, last test run, active agents, human interventions, links and token use per model;
- a `stage_change` straight away (within about 5 s) when the stage or the status changes;
- `human_intervention` when a person answers questions, sends a change request or resumes, and `artifact` for the pull request and the deploy;
- the compulsory `done` when the run finishes, with any verdict. A run stopped by Ctrl+C or an error sends a last heartbeat with `status: blocked` instead, and `resume` picks reporting up again.

The status is one of the guide's four: `waiting_on_human` while the run waits for answers, `blocked` after an error, `done` at the end, and `working` otherwise.

**Configuration** lives in `.env` (see `.env.example`), so the address and token can change on the day without touching code:

```
FACTORY_FLOOR_URL=<the Factory Floor events URL, see .env.example>
FACTORY_FLOOR_TOKEN=<your factory floor token>
FACTORY_FLOOR_TEAM=promptstorm
```

`.env.example` leaves the URL empty, so nothing is sent until you fill it in. Every message is sent with `Authorization: Bearer <FACTORY_FLOOR_TOKEN>` and carries `"team": "promptstorm"` in its body. The team id is always sent in lower case; without `FACTORY_FLOOR_TEAM` it is `team_name` from `factory.toml`, lowered. The token is the team's secret: keep it in `.env` only, never in a commit.

An empty URL turns reporting off. The environment wins over `.env`. Reporting runs on a background thread in the run process, so it keeps going while an agent works. It never stops a run: each send times out after 5 s, it stays under 20 messages a minute (the server allows 30), and every attempt is a `floor_push` event in `events.jsonl` with the HTTP status. The token is never logged.

**Try it locally:**

1. `uv run factory floor-mock` (accepts the token `dev-token` for team `promptstorm`; add `--token alpha=t1 --token beta=t2` for more teams).
2. Open `http://127.0.0.1:8787/`.
3. Put the two lines it prints into `.env` (in place of the competition values) and start a run.

The page shows each team's tile: the stage strip with the current stage, status, the `now` line, progress, tests, agents, interventions, usage per model, a LIVE badge once there is a deploy link, STALLED after 3 minutes of silence, and the finish place after `done`. Below the tiles is every message received, with its answer code (202, 400 with the problems, 401, 429) and its body.

## Where the results end up

Three places, so that any way the organisers collect the code finds it:

1. **The run copy**: `<runs folder>/<run id>/repo`, at the last green commit, with the full commit trail. Commit messages start with `factory:` and name the feature (`f3/7 done: <title>`).
2. **A local branch `factory/<run id>`** in the pristine repo (the clone in `workspace/`, or the local path you gave). It is updated after each finished feature. The branch you have checked out and its files are never touched. Check it out with `git -C <repo> checkout factory/<run id>`.
3. **Pushed** to branch `factory/<run id>` on the original URL, only if the repo was given as a URL and you passed `--push` or ticked the push box. With a local path, `--push` or the box pushes nothing. A failed push is logged and shown, never fatal.

### The spec of each run

`docs/specs/<run id>.spec.md` travels with the code: what was asked, the goal, decisions and assumptions, units of work with their criteria, the dependency map and who approved the plan. It is committed on its own, before any test or code. With `trail = true` the end of the run adds the change requests it took and a Result section with the status of each unit. The Manager of a later run gets up to 4,000 characters of the newest specs as earlier decisions; where they disagree with the code, the code wins.

- **It holds the request in the words it was written in.** Secrets are redacted, client names and details are not. Check that before you use a public repo, or set `spec_dir = ""`. The trail (`factory-logs/`) also holds the problem text and has its own switch, `trail`.
- The Coder cannot change `*.spec.md` files, in any stack.
- A spec that cannot be saved never stops a run: when the repo ignores the folder, or its lint rejects the file, the run goes on without it and the report says why. A `.prettierignore` in the repo gets a line for the folder.

**Delivery after the push** (needs the [GitHub CLI](https://cli.github.com) signed in with `gh auth login`, scopes `repo` and `workflow`). At the end of a run the factory builds the code once (the build check: `npm run build` or `tsc --noEmit`, `compileall` for Python, Gradle or Maven without tests; a failed build turns `full_green` into `partial`). When the repo is a GitHub URL and the push worked, it then opens a pull request from `factory/<run id>` with the run report as its body (a draft unless the verdict is `full_green` and the build did not fail), updates that pull request on a resume, and posts the factory's review (reviewer verdict, required changes, standards hits, build result) as a comment. **Merging is off by default.** With `--merge` it waits for the repo's checks and squash-merges only if the verdict is `full_green`, the Reviewer approved every feature, the build did not fail, and no secrets or waived standards hit was recorded; it never uses `--admin` or `--auto`, and a repo that requires a human approval is left for a person. With `--deploy` it then runs the repo's deploy workflow (`deploy_workflow` in `factory.toml`, else any active workflow with "deploy" in its name) and waits for it. Every step is shown in the report's *Delivery* section and on the run page; a failed step is logged, never fatal.

The runs folder is `../factory-runs` next to this repo (override with the environment variable `FACTORY_RUNS_ROOT`). A run folder holds:

| File | Content |
|---|---|
| `repo/` | the run copy |
| `report.md` | final report: verdict, features, delivery branch and sha, unresolved review points |
| `status.md`, `status.json` | latest status report and the same data as JSON |
| `events.jsonl` | every step, one JSON line each (no secret values) |
| `state.json` | features, last green sha and the run's overrides; what `resume` reads |
| `features.json` | the Manager's output: summary, features, questions, assumptions |
| `CONTEXT.md` | the analyst's picture of the repo |
| `RULES.md` | the rules text the agents got (from `rules/` and the repo) |
| `questions.json`, `answers.json` | the Manager's questions and your answers |
| `spec.md` | the plan a person is asked to approve, or approved (only with the approval step) |
| `approval.json`, `approval-decision.json` | which plan is waiting, and the decision on it |
| `answers-used.json` | which answers the features were built with, and which were assumed |
| `impact.json`, `changes/*.impact.json` | whether the problem / a change request modifies tested behaviour, and the tests retired for it |
| `pr-body.md` | the pull request description: summary, traceability ledger, gate results, report |
| `status-outbox.jsonl`, `tickets.json` | status payloads not yet sent; auto-tickets opened |

`<runs folder>/latest-status.md` always holds the newest status. If `status_export_path` is set in `factory.toml`, the status is also copied there on every update.

## Models (`litellm.yaml`, proxy key `sk-factory-local`)

Agents never call a provider directly; they use four aliases through the proxy. All four run on OpenRouter (key `OPENROUTER_API_KEY`). When a model fails or rate-limits, LiteLLM falls back to OpenRouter's free Muse Ember 1.1 (`openrouter-fallback`), then to the organisers' (Team AIFWD) `qwen3-coder-next` (`aifwd-fallback`, off unless `AIFWD_API_BASE` and `AIFWD_API_KEY` are set). Free endpoints log inputs: never run a proprietary repository through them; take `openrouter-fallback` out of `router_settings.fallbacks` first. Do not add aliases.

| Alias | Used by | Model |
|---|---|---|
| `coder` | Coder | DeepSeek V4.1 Flash 1017 |
| `planner` | Manager, planner, test writer, stack setup, change impact | DeepSeek V4.1 Flash 1017 |
| `reviewer` | Reviewer | Kimi K3.1 Pro |
| `cheap` | Analyst summary, PR "What changed and why" | DeepSeek V4.1 Flash 1017 |

## Settings

`factory.toml`; an unknown key is an error. The ones you will touch on Saturday:

| Setting | Default | Meaning |
|---|---|---|
| `team_name` | `promptstorm` | Name in the status report and on the Factory Floor mock |
| `run_budget_s` | 10800 | Longest a run or a resume may work, wall clock (3 h) |
| `feature_budget_s` | 2400 | One feature |
| `status_interval_s` | 180 | How often `status.md` is rewritten |
| `status_export_path` | unset | Also copy the status here |
| `size` | `standard` | Size of a run when `--size` is not given: `fix` or `large` go over `max_features`, the two budgets and `approval` here |
| `question_timeout_s` | 120 | How long to wait for answers |
| `ask_questions` | true | false = never wait |
| `approval` | `off` | `required` = wait for a person to approve the plan before anything is built |
| `approval_timeout_s` | 1800 | How long to wait for that; then the run stops and can be resumed |
| `approval_max_rounds` | 3 | Plans shown for one problem before the run stops |
| `spec_dir` | `docs/specs` | Folder in the target repo for each run's plan; it holds the request's own words. Empty = off |
| `push` | false | Push `factory/<run id>` to the repo URL |
| `build_check` | true | Build the finished code once at the end (a failed build turns `full_green` into `partial`) |
| `pr` / `pr_review` | true / true | With push: open a pull request / post the factory's review comment on it |
| `merge` / `deploy` | false / false | Merge the pull request when all gates and checks pass / run the deploy workflow after it (`--merge`, `--deploy`) |
| `deploy_workflow` | empty | Workflow file or name to run for a deploy; empty = auto-detect |
| `pr_base` | empty | Base branch of the pull request; empty = the `--ref` branch, else the default branch |
| `build_timeout_s` / `checks_timeout_s` / `deploy_timeout_s` | 600 / 900 / 900 | Limits for the build, for waiting on the repo's checks, and for the deploy run |
| `rules_dir` | `rules` | Folder of organiser rules, see [rules/README.md](rules/README.md) |
| `stack` | `auto` | A profile name, or `auto` |
| `test_cmd` | `[]` | Test command override, as a list of arguments |
| `max_features` | 8 | Upper limit of features the Manager may plan (`factory.toml` sets 3: hackathon problems are small) |
| `prices_per_mtok` | empty | USD per 1M tokens per alias, e.g. a `[prices_per_mtok]` table at the end of the file with `planner = 0.5`. Without it the status shows `$0.00` cost (tokens are still counted) |
| `coder` | `aider` | `aider` or `openhands` |
| `coder_timeout_s` | 300 | One coder call |
| `coder_map_tokens` | 512 | Aider's repo map; smaller keeps Coder requests under a free tier's per-minute token cap |
| `coder_typecheck` | true | TypeScript repos: Aider type-checks after each edit (`factory.typecheck`) and fixes compile errors in the same session |
| `provider_wait_s` | 60 | A Coder call stopped on a rate limit or a too-large request: wait this long, then the next loop |
| `provider_error_cap` | 3 | That many Coder provider errors in a row end the feature's loop (the retry pass gets another go) |
| `supersede_tests` / `supersede_initial` | true / true | Classify each change request (and the problem statement, against the repo's own tests) as additive or modifying; retire the tests of replaced behaviour in a `factory: retire` commit |
| `supersede_max_tests` | 10 | Most tests one change may retire; the rest are logged, not retired |
| `supersede_initial_max_tests` | 3 | The same cap for the problem statement, which retires the repo's own tests. A "modifies" answer must also quote the sentence of the change that replaces old behaviour; a quote not found word for word makes it additive (nothing retired, `downgraded_evidence` in the `change_impact` event) |
| `destructive_guard` | true | Block destructive operations (drop or reset a database, table or column, delete without WHERE, `rm -rf /`, force-push, infra destroy) in code the agents add, before install or tests run it; destructive install, test, build and lint commands never start (`destructive_blocked` event) |
| `guard_env` | true | At run start, remove database URLs and cloud credentials from the environment every command inherits (`env_guard` event lists the names) |
| `guard_env_keep` | `[]` | Variable names `guard_env` keeps, for example `["DATABASE_URL"]` for a local test database |
| `reviewer_cited_only` | true | Drop a Reviewer required change that does not start with its reason ((a) checklist or rule, (b) security, (c) criterion or contract); a rejection with none left counts as approved (`review_uncited_dropped` event) |
| `status_url` | empty | POST the status JSON here every `status_interval_s` (empty = off); queued in `status-outbox.jsonl` when offline |
| `status_fields` | `{}` | Payload key -> status field (`features_done`, `delivery.pr.url`), `"{tests_passed} of {tests_total}"` or `"=literal"`; dotted keys nest. `{}` = tasks done, stage, tests, commits, cost |
| `status_headers` | `{}` | Extra headers; `${NAME}` is read from the environment, e.g. `Authorization = "Bearer ${STATUS_TOKEN}"` (a token literal is refused) |
| `status_timeout_s` / `status_retries` / `status_queue_max` | 5 / 2 / 500 | Per POST |
| `security_check` | true | Security gate before each green commit; `security_semgrep`, `security_dep_audit` switch the parts |
| `security_semgrep_config` | `p/default,p/owasp-top-ten` | semgrep rulesets (download, need network) or local rules files/folders, comma-separated |
| `security_block_severity` / `security_timeout_s` | `high` / 300 | Findings at or above this go back to the Coder / limit per tool |
| `tickets` / `tickets_max` | true / 3 | Failed PR checks or deploy: open a GitHub issue and queue a change request, at most this many per run |
| `tickets_wait_checks` | false | Without `--merge`, still wait for the PR's checks so a failure is ticketed |
| `pr_summary` | true | One `cheap` call for the PR's "What changed and why"; false = the fixed summary |

## Trial result (before v2)

On TinyDB the trial factory passed 29/29 hidden tests on 4 requests. Lessons are in [docs/BUILD-GUIDE.md](docs/BUILD-GUIDE.md).

## Licence

MIT, see [LICENSE](LICENSE).
