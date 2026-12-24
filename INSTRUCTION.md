# How to run the factory

This guide is for someone who has just cloned the repo. You can drive the factory from a command line or from a local web page (the control screen). Both start the same run.

You give the factory two things: a **problem statement** (a markdown file or pasted text) and a **repo** (a git URL or a local path). It splits the problem into features, builds each one test-first, and leaves the result as commits on a branch. Nobody edits the code after you press Start. For how it works inside, read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). For the full list of commands and settings, read [README.md](README.md).

## 1. What you need

- [uv](https://docs.astral.sh/uv/) and git. Python 3.12 is installed by uv in the next step.
- The toolchain of the language you will build in (for example Node for TypeScript, a JDK and Maven for Java). The factory installs the project's dependencies, not the language.
- API keys for the models. The factory never calls a provider directly. Every agent asks the LiteLLM proxy for one of four aliases: `planner`, `reviewer`, `cheap`, `coder`. `litellm.yaml` maps each alias to a real model. Edit that file to use other models, but keep the four alias names.
- `.env` holds the keys. Copy `.env.example` to `.env` and fill it in. The shipped `litellm.yaml` reads `AIFWD_API_BASE` and `AIFWD_API_KEY` (the model endpoint) and `OPENROUTER_API_KEY` (the fallback). `uv run factory proxy` refuses to start if `AIFWD_API_BASE` or `AIFWD_API_KEY` is empty, and warns if `OPENROUTER_API_KEY` is. If you use other providers, edit `litellm.yaml` and start LiteLLM by hand with your keys exported (see section 8).
- Optional: the [GitHub CLI](https://cli.github.com), signed in with `gh auth login` (scopes `repo` and `workflow`). It is needed only to open a pull request, merge or deploy.
- Optional: `semgrep`, `pip-audit` and `gitleaks`. If a scan tool is missing, the factory skips it and logs that.

The factory has only been run on Windows 11. The code has branches for macOS and Linux that have not been run.

## 2. Set up once

```
uv python install 3.12
uv tool install "litellm[proxy]"
uv tool install --python 3.12 aider-chat
uv sync
cp .env.example .env        # then put your keys in .env. Never commit it.
```

Optional check of the practice repos (clones TinyDB and prepares a TypeScript repo; needs GitHub access, and Node for the second):

```
uv run factory setup
```

Check `factory.toml` before the first run:

- `team_name` is the name shown in the status report.

Start the proxy in its own terminal and leave it running:

```
uv run factory proxy
```

It listens on `127.0.0.1:4000`. A run checks the proxy first and fails fast if it is not up.

## 3. Start a job

### From the control screen

In a second terminal:

```
uv run factory ui
```

Open http://127.0.0.1:8765/. On **New run**:

1. Paste the problem statement, or load a `.md` or `.txt` file.
2. Enter the repo URL or a local path. Optional: a ref (branch, tag or sha), a stack, a test command, the coder.
3. Leave **Push** unticked unless you want the branch pushed to the repo's URL. Push works only when the repo is a URL.
4. Press **Start run**.

Only one run can be active at a time. The run is its own process, so it keeps going if you close the browser or restart the screen.

### From the command line

```
uv run factory run --problem problem.md --repo https://github.com/org/project.git
uv run factory run --problem problem.md --repo ../some-local-repo --ref main --no-questions
```

Flags of `run`:

| Flag | What it does |
|---|---|
| `--problem FILE` | The problem statement (markdown). `--request` is an alias. Required. |
| `--repo URL_OR_PATH` | The repo. Without it, `target_repo` from `factory.toml` is used. |
| `--ref REF` | Branch, tag or sha to start from. With a local path the factory checks that ref out (detached HEAD) and needs a clean working tree. |
| `--stack NAME` | Stack profile instead of detection: `python-pytest`, `node-jest`, `node-vitest`, `java-maven`, `java-gradle`, `go`, `dotnet`, `rust-cargo`, `ruby-rspec`. |
| `--test-cmd "CMD"` | Test command. Put `{junit}` where the JUnit report path goes, for example `"npx vitest run --reporter=junit --outputFile={junit}"`. |
| `--coder aider\|openhands` | Coder for this run. Aider is the default. |
| `--push` | Push `factory/<run id>` to the repo's URL, and open a pull request if it is a GitHub URL. |
| `--merge` | Squash-merge the pull request if every gate and the repo's checks pass. Needs `--push`. |
| `--deploy` | Run the repo's deploy workflow after the merge. Needs `--merge`. |
| `--no-questions` | Do not wait for answers; use the Manager's assumptions. |
| `--run-id NAME` | Name of the run folder. Default: timestamp and the problem file name. |
| `--team NAME` | Team name in the status report. |

These flags apply to that run only. `factory.toml` is not changed. The `run` command prints nothing while it works. At the end it prints the verdict, the run folder, the report path and the delivery branch. Use the files in section 4 to follow it while it runs.

## 4. Follow the job through each stage

The order is the same every time.

| # | Stage | What happens |
|---|---|---|
| 1 | **Problem + repo** | The run starts and a budget is logged. |
| 2 | **Intake + stack** | A git URL is cloned once into `workspace/` (a pristine copy that is never edited). The factory works on a separate copy in the run folder. It detects the language and test runner, installs dependencies and runs the existing tests once as a baseline. If it cannot find a test command it asks you (or ends `stack_unknown` when questions are off). |
| 3 | **Analyst** | Reads the file tree, a symbol index and the rules files. Writes `CONTEXT.md` and `RULES.md`. |
| 4 | **Manager** | Splits the problem into 1 to 3 ordered features (`max_features` in `factory.toml`; 8 at most). It may ask up to 5 questions (see below). Writes `features.json`. |
| 5 | **Planner** | A plan for the feature: acceptance criteria and up to 6 tasks. |
| 6 | **Test Writer** | Writes tests before any code: visible tests, plus a hold-out file the Coder never sees. New tests must fail for the right reason. |
| 7 | **Coder** | Aider changes the source only. It may not touch tests or test config. |
| 8 | **Verifier** | Runs the repo's test command and reads the JUnit XML. This alone decides green. A worse result is reverted to the last green commit. |
| 9 | **Hold-out check** | When the visible tests are green, the hold-out tests run once. The Coder is told only the names of failing ones. |
| 10 | **Scans and review** | Before each green commit: secrets scan, house standards scan and security gate. A hit is reverted and sent back to the Coder. Then the Reviewer checks the diff against `checklists/standards.md` and `rules/`. (A separate guard blocks destructive operations in added code before any test runs it.) |
| 11 | **Green commit** | The feature is committed. The next feature builds on it. A failed feature is reset and the run moves on. |
| 12 | **Delivery** | The branch `factory/<run id>` is updated after each finished feature. |
| 13 | **Build check, Pull request, CI checks, Merge, Deploy** | At the end. The build check runs when at least one feature is done or partial and `build_check` is on. The pull request needs a push. Merge and deploy run only if you asked for them. |

Stages 5 to 12 repeat for each feature. A feature that needs a failed one is `skipped`: the run page and the report give the reason. After the last feature, failed or partial features get one retry if budget remains, and a skipped feature runs then if what it needs was built.

The `station` line in `status.md` shows where the run is: `understand` (stack, Analyst, Manager), `plan`, `test`, `build` (the Coder), `verify`, `review` or `done`.

### On the control screen

The run page shows a diagram of these stages with a status for each. Click a stage to see its events, errors and timing. It also shows the status block, the feature list, tests passing, commits, tokens, time left, the questions, a live event tail, the delivery branch and delivery lines. The buttons are **Stop**, **Resume** and **Open report**. **Runs** lists past runs, newest first.

### In files

Every run has a folder under the runs folder. It is `../factory-runs` next to this repo, or the path in the environment variable `FACTORY_RUNS_ROOT`. The folder name is the **run id**, for example `20261212-143015-problem`.

- `status.md` is rewritten every 180 seconds. It has a title line and six fields: task, station, tests, commits, cost, stuck on. `<runs folder>/latest-status.md` always holds the newest one.
- `events.jsonl` has one JSON line per step: stack, plan, tests written, coder calls, verifies, reverts, reviews, scans, delivery. Model calls carry token counts. No secret values are written.
- `state.json` holds the features and the last green commit. `resume` reads it.
- `<run id>.console.log` sits next to the run folder. It exists only for runs started from the screen.

To follow the log live:

```
tail -f ../factory-runs/<run id>/events.jsonl
```

In PowerShell: `Get-Content ..\factory-runs\<run id>\events.jsonl -Wait`.

### Questions to you

The Manager asks questions. The stack step also asks for a test command it cannot find, the database step asks to retry or continue when the database does not start, and the run asks once when the problem does not match the code. They are saved in `questions.json`. On the run page, type your answers and press **Send answers**. Only questions marked `blocking` pause the run, for at most 120 seconds (`question_timeout_s`). Others use the Manager's stated assumption at once. An unanswered question also falls back to its assumption. `answers-used.json` and the report say which answers were given and which were assumed. With `--no-questions` the run never waits.

## 5. Stop, resume, change requests

- **Stop** on the run page asks you to confirm, then ends the run. Ctrl+C in a terminal does the same. The run stays resumable.
- **Resume**, or the command below, continues from the last green commit. It keeps the run's overrides (`--push`, `--merge`, `--deploy`, `--team`, `--coder`, `--stack`, `--test-cmd`, `--no-questions`). It gets a fresh time budget (`run_budget_s`).

  ```
  uv run factory resume <run id>
  ```

  A run that stopped before the Manager produced its features cannot be resumed. Start a new run.
- **Change request.** To add work to a run that is going, paste it into the **Change request** box on the run page and press **Send change**, or:

  ```
  uv run factory change <run id> change.md
  ```

  Between features, the Manager plans only the work the change needs and adds it as new features on the same branch. A stopped run picks it up on Resume. A change that replaces behaviour an earlier test checked can retire those tests, in a commit that starts `factory: retire`.

## 6. Where the results end up

1. **The run copy:** `<runs folder>/<run id>/repo`, at the last green commit. Commit messages start with `factory:` and name the feature, for example `f3/7 done: <title>`.
2. **A local branch `factory/<run id>`** in the repo you gave (or in its clone under `workspace/`). The branch you have checked out is never touched. To see it:

   ```
   git -C <repo> checkout factory/<run id>
   ```
3. **A pushed branch and a pull request**, only if the repo was a URL and you used `--push`. A pull request is opened with the report as its description (a draft unless the run is fully green and the build passed). The factory also posts its review as a comment. Merge is off unless you passed `--merge`.

Open the report with **Open report** or read `<runs folder>/<run id>/report.md`. It has:

- the **verdict**: `full_green` (all features done), `partial`, `no_progress`, `stack_unknown` or `error`;
- the delivery branch, the checkout command and the final commit;
- a table of features with status, attempts, new tests, hold-out result and reviewer result;
- warnings: a feature done with no new tests, green but not approved by the Reviewer, or failed with the reason;
- the questions, with answered or assumed;
- the Delivery section (build, pull request, checks, merge, deploy);
- the guardrails table, token usage, and known-failing baseline tests.

### The trail in the delivered repo

At the end of a run that built something (and before each mid-run push), the factory commits a trail into the repo itself, in one commit. Nobody writes it by hand. It is built from the run's events, with no model call, and secrets are redacted first.

- **`FACTORY.md`** at the root: how the factory works, how it tested its own work, the decisions it made and why, and where it got stuck and what the operator did.
- **`factory-logs/<run id>/`**: the event log (every agent's steps, model calls and test runs), the problem, the plan, each feature's plan and request, questions and answers, change requests, the impact check, the last report, browser screenshots, and `prompts/` with the agent prompt templates. `.env` files are never copied.
- **`README.md`**: a "Changes by the factory" section between markers. It is rebuilt on every run, so earlier runs' entries stay.

To switch the trail off, set `trail = false` in `factory.toml`. The code is in `factory/trail.py`.

The run's plan is saved separately, as **`docs/specs/<run id>.spec.md`**, in a commit of its own before the first feature. The trail adds the change requests and the result to it at the end. The next run on the same repo reads the newest specs, so start it from a branch that has them. Set `spec_dir` in `factory.toml` to another folder, or to `""` to switch it off.

Both hold the problem statement in its own words. Secrets are redacted, client names and details are not: check the text before you use a public repo.

Exit codes of `run` and `resume`: 0 for `full_green` or `partial`, 2 for `no_progress`, 1 for anything else, 130 after Ctrl+C.

## 7. Settings you are likely to change

Settings live in `factory.toml`. An unknown key is an error. The rest are in [README.md](README.md#settings).

| Setting | Default | Meaning |
|---|---|---|
| `team_name` | `promptstorm` | Name in the status report |
| `run_budget_s` | 10800 | Longest a run may work (3 hours) |
| `feature_budget_s` | 2400 | Longest one feature may take |
| `coder` | `aider` (shipped file) | `aider` or `openhands` |
| `coder_timeout_s` | 300 | One coder call |
| `stack` / `test_cmd` | `auto` / unset | Force a stack profile or a test command |
| `push` | `false` | Push the branch to the repo URL |
| `ask_questions` | `true` | `false` = never wait for answers |
| `question_timeout_s` | 120 | How long to wait for answers |
| `status_interval_s` | 180 | How often `status.md` is rewritten |
| `rules_dir` | `rules` | Folder of rules the agents follow |

**The rules folder.** `rules/` holds markdown files with the standards the agents must follow. This repo ships two: `rules/potato.md` (login with Potato) and `rules/sunset-ui.md` (web UI with Sunset UI; used only when the repo already lists the Sunset UI package). At the start of each run the factory joins these files, then the target repo's own rules files (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` and similar), into `RULES.md` in the run folder, cut at about 12,000 characters. Put the most important rules first. The Reviewer also checks each diff against `checklists/standards.md`. See [rules/README.md](rules/README.md).

## 8. When something goes wrong

| What you see | Do this |
|---|---|
| The proxy is not reachable | Start `uv run factory proxy` and leave it running. Check it with `curl http://127.0.0.1:4000/health/liveliness`. |
| `factory proxy` says `AIFWD_API_KEY` or `AIFWD_API_BASE` `is missing` | Fill it in `.env`, or start LiteLLM by hand with your keys exported: `set -a; source .env; set +a; litellm --config litellm.yaml --host 127.0.0.1 --port 4000`. |
| `stuck on: waiting for answers` | Answer on the run page and press **Send answers**, or wait for the timeout. |
| The screen asks for a test command, or the run ends `stack_unknown` | Give a command that runs the tests and writes JUnit XML, with `{junit}` where the path goes. With questions off, start a new run with `--stack` and/or `--test-cmd`. |
| Wrong stack detected | Start a new run with `--stack <profile>`. |
| No new events for 10 minutes, or `stuck on: rate limited` | Look at the proxy terminal and the health URL. Fix or restart the proxy, then **Stop** and **Resume**. |
| A feature is `failed` | Leave it. The run goes on, and retries failed features once at the end if budget remains. |
| The coder keeps failing or timing out | Check the `coder` alias in `litellm.yaml` (model name, quota). As a last resort start a new run with `--coder openhands` or `--coder aider`. |
| The browser or the screen process died | The run keeps going. Run `uv run factory ui` again; the run is still listed. |
| Resume refuses | The run stopped before the Manager finished. Start a new run. |

Resume keeps the overrides the run started with and does not take new ones. To change the stack, test command or coder, start a new run.

Do not use `--host 0.0.0.0` with `uv run factory ui` on an untrusted network. The control screen has no login.
