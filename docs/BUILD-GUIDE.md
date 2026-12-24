# Saturday on-site build guide

## Saturday with v2

**Read this section first.** The factory is now built and brought to the event (v2, branch `feature/v2`): it takes a problem statement and a repo in any supported language, splits the problem into features, and builds them while you watch. Everything from section 1 down is the trial guide. It is kept for the lessons, traps and reference tables; where it says "rebuild on site", ignore that, the factory already exists. Commands and settings are in [README.md](../README.md).

Rules of the day (from the organisers' deck): free or open models only at run time (no Claude); after the reveal nobody edits code, but you may watch, restart and answer the factory's questions; every run must leave commits, logs and cost.

**The organisers' agenda (sent 11 Dec).** It replaces every time further down this guide.

| Time | What happens | What we do |
|---|---|---|
| 9:30 | Check in, set up | Mac on, proxy and control screen started. Ask whether bringing a factory built beforehand is fine. |
| 10:00 | Kickoff: guidelines, reporting protocol, code standards, model access | Write down the reporting format, the standards and the model details (NOTES questions 2 and 3). |
| 10:30 to 2:30 | Build window; checkpoints at 11:30, 12:30 and 2:00; working lunch at 1:00 | Adapt, do not rebuild: models into `litellm.yaml` and the model check, standards into `rules/`, the status report to their protocol, a dry run. Have the dry-run results and the control screen ready at each checkpoint. |
| 2:30 | Problem revealed. Fork the repo, start the factory, hands off | "At reveal" below. |
| 3:30 | Change request lands mid-run | "At 3:30: the change request" below. |
| 4:30 | Factories stop, submissions close | Press **Stop** by 4:25 if the run is still going; delivery checked right after (step 8 below). |
| 4:30 to 5:15 | Judges verify every run, shortlist 5 | Stay by the Mac; open the report and the PR for them. |
| 5:30 | Finals, 4 minutes per team | The pitch, with the backup recording ready. |

Also from the organisers: teams of 1 to 3 (with 3, at least 2 on site); after the run starts only the free open models they share (no Claude or GPT); no touching the code after the reveal; no client code or data. Bring laptops, chargers, tools installed and **a backup recording of the demo**.

### Kickoff checklist (do before the reveal; most of it before Saturday)

Do these in order. Each has a check.

1. **Install toolchains** for the stacks the organisers may pick. The factory installs a project's dependencies, not the language. On the Mac: `brew install node`, `brew install --cask temurin@21` plus `brew install maven`, `brew install go gotestsum`, and the rest from "Mac prep" in 3.12. Check: `node -v`, `java -version`, `mvn -v`, `go version`.
2. **Git identity and access.** `git config --global user.name` and `user.email` set (section 5, step 5). To clone a private repo or push, the Mac must already be logged in to GitHub with its own credentials.
3. **Keys in `.env`.** `cp .env.example .env`, then put the free-model keys in it. `.env` is git-ignored: never commit it, never paste it into a chat or a doc. Check: `git status` does not list `.env`.
4. **Fill `litellm.yaml`** with the organisers' endpoint and models: change each `model:`, add `api_base` and `api_key: os.environ/<NAME>` (see 3.11). Keep the four alias names `coder`, `planner`, `reviewer`, `cheap`; do not add aliases. The file also has two fallback routes, `coder-fallback` and `openrouter-fallback`, and a `router_settings.fallbacks` block that sends failed requests to Groq and OpenRouter: edit or delete those as well, so that every route uses only the organisers' endpoint. Point `planner` and `reviewer` at the strongest model you have. Start the proxy in its own terminal and leave it running:
   - If you still use Groq and OpenRouter keys: `uv run factory proxy`. Note that this command only reads `GROQ_API_KEY` and `OPENROUTER_API_KEY` from `.env` and refuses to start without `GROQ_API_KEY`.
   - For any other provider key, start litellm by hand with the keys exported, as in section 5 (`set -a; source .env; set +a; litellm --config litellm.yaml --host 127.0.0.1 --port 4000`).
   - Check: `curl http://127.0.0.1:4000/health/liveliness`. Then time one real request per alias (section 5, "At kickoff") and set `coder_timeout_s` from what you see (start at 300).
5. **Drop the organisers' rules into `rules/`** as markdown (see [rules/README.md](../rules/README.md)). Check: the files are there; they are read at the start of each run into `RULES.md` in the run folder.
6. **Set `factory.toml`:**
   - `team_name`: the team name for the status report.
   - `run_budget_s` (10800, 3 h) is the longest any run may take. A feature also stops at `feature_budget_s` (2400 by default). There is no clock-time stop: watch the time and press **Stop** before the deadline; Stop keeps every finished feature and writes the report and branch.
   - `prices_per_mtok` (optional): USD per 1M tokens per alias. Without it the status shows `$0.00` cost, tokens are still counted.
   - `status_export_path`: where the organisers want the status file. Leave it unset until you know (open question 3 in section 7). The status is always written to the run folder and to `latest-status.md` in the runs folder anyway.
   - Leave `push = false` unless the organisers collect code from a git URL (open question 9). Push works only when the repo was given as a URL; with a local path nothing is pushed.
7. **Dry run on the evals.** With the proxy up: `uv run factory setup` (prepares `workspace/tinydb` and `workspace/ts-shop`), then
   `uv run factory eval --only 11-ts-shipping 01-pluck`.
   `11-ts-shipping` is the TypeScript repo (Jest), `01-pluck` the TinyDB (pytest) one. Pass: both rows `full_green` and all hidden tests passing in the table `evals-<timestamp>.md` in the runs folder. Expect 10 to 25 minutes each on slow free models. If time allows also run `05-multi-feature` (three features on TinyDB: proves the feature loop and resume). Do not start the dry run later than an hour before the reveal.
8. **Backup recording (before Saturday).** Screen-record one whole run on the control screen (New run, Features, a question answered, a change request sent, the report and the PR). Keep it under 4 minutes after editing, on the laptop and on a USB stick. It is the fallback for the finals if a live run misbehaves.
9. **Try the control screen once.** `uv run factory ui`, open http://127.0.0.1:8765/, start a small run, wait until the Features list has appeared on the run page, press Stop (it asks you to confirm: **Yes, stop**), then press Resume. Resume refuses a run that was stopped before the Manager split the problem, so do not stop earlier. Everyone who may operate the factory should have done this once.

### At reveal

1. Save the problem statement to a file (for example `problem.md`) or keep it ready to paste. Get the repo URL or path and the ref from the organisers. Ask the organisers any open questions.
   - **Fork the repo** on GitHub with the team's account and give the factory **the fork's URL**, never the organisers' repo. The PR, merge and deploy then all happen on the fork.
   - **Turn on Actions in the fork:** a new fork has GitHub Actions off. Open the fork's **Actions** tab and press the button that enables workflows. Without that the repo's CI never runs on our PR (the checks show "none") and Deploy cannot start their workflow.
2. Start the run: on the **New run** page paste the problem, the repo, the ref; leave Stack on `auto`, Test command empty and Size on `standard` unless you know better; leave **Push** unticked unless the organisers collect from a URL (it pushes only if the repo is a URL). With Push on, the factory also opens a pull request with the report as its description and posts its review as a comment. Tick **Merge when checks pass** and **Deploy after merge** only if the organisers said yes (NOTES question 7); unticked, the run stops at the PR. With a local path and a ref, the factory checks out that ref in your repo (detached HEAD) and needs a clean working tree. Press **Start run**. Or from the shell:
   `uv run factory run --problem problem.md --repo <url-or-path> --ref <ref>`
3. **Hands off the code from now on.** Allowed: watching, answering questions, Stop and Resume, restarting. Not allowed: editing the target repo, its tests, or the factory's code or prompts. **Not confirmed, ask the organisers first:** changing a setting such as a budget or a model in `litellm.yaml`. Until NOTES question 4 is answered, default to watch, restart and answer only.
4. **Watch the first 5 minutes.** The station should move through understand (analyst, then Manager), then plan, test, build, verify, review. The baseline test run in the first minutes is where an unknown stack shows up: if the screen asks for the test command, answer it (see "When stuck").
5. **Answer the Manager's questions** on the run page. Only `blocking` questions pause the run, for at most `question_timeout_s` (2 minutes); the others use their defaults immediately. A blank or missing answer means the Manager's default assumption is used; the report says which ones were assumed. The run id is shown at the top of the run page (for a screen-started run: start time plus a slug of the problem's first line).
   - **Approve the plan.** With **Approve the plan before building** ticked (it is by default on the New run page), the run then shows its plan and builds nothing until someone presses **Approve**. Untick it before Start if nobody will be there to decide.
6. **At 3:30: the change request.** Do not stop the run. Paste the change into the **Change request** box on the run page and press **Send change** (or save it to a file and run `uv run factory change <run id> change.md`). When the feature being built now ends, the Manager plans only the work the change needs and adds it as new features (numbered after the existing ones); they show up in the Features list, are built in the same run and land on the same branch and PR. Its questions are not asked: their default assumptions are used and listed. The report gets a "Change requests" section with the time and the features added. If the run had already finished or was stopped, send the change and press **Resume**: Resume picks it up. Known limit: the factory keeps every earlier test passing, so a change that reverses behaviour a finished feature already tested cannot go green; that feature ends `partial` or `failed` and the report says why.
7. **Leave a trail.** The factory records commits, `events.jsonl`, `report.md` and `status.md` by itself. You add one line per intervention to a shared file: time, what you did, why. Do not delete run folders.
8. **By 4:20, before the 4:30 stop:** open the report (**Open report**). Note the final sha and branch `factory/<run id>`. Confirm the code is where the organisers will look: the run copy, the local branch in the repo you gave, and the pushed branch (URL repos only, and only if push was on). With Push on, also check the PR link and the Delivery lines (build, PR, checks, merge, deploy) at the top of the report and on the run page. If they want something else (a zip), that is a small step to add now.

### When stuck

| What you see | Do this |
|---|---|
| `stuck on: waiting for approval of the plan` | The run waits for a person. Read the plan on the run page and press **Approve** or **Request changes** (or run `uv run factory approve <run id>`). After `approval_timeout_s` the run stops with nothing built: approve, then press **Resume**. To run without this step, untick **Approve the plan before building** on the New run page. |
| `stuck on: waiting for answers` | A `blocking` question is open. Answer on the run page and press **Send answers**. Or wait: after `question_timeout_s` the defaults are used. |
| The run ends `stack_unknown` with questions off (`--no-questions`, or "Skip questions" ticked) | With questions off the factory cannot ask for the test command, so an undetectable stack ends the run. Start a new run with `--stack <profile>` and/or `--test-cmd "<cmd with {junit}>"`. |
| The screen asks for a test command, or the run ends `stack_unknown` | Give the command that runs the tests and writes a JUnit XML file, with `{junit}` where the report path goes. If the run already ended, start a new run with the override, for example `uv run factory run --problem problem.md --repo <url> --stack node-vitest --test-cmd "npx vitest run --reporter=junit --outputFile={junit}"`. Commands for each runner are in 3.12 (table A). |
| Wrong stack detected | Start a new run with `--stack <profile>`. Profiles: `python-pytest`, `node-jest`, `node-vitest`, `java-maven`, `java-gradle`, `go`, `dotnet`, `rust-cargo`, `ruby-rspec`. |
| No new events for 10+ minutes, or `stuck on: rate limited` | Look at the proxy terminal and `curl` the health URL. Fix or restart the proxy. Then **Stop** and **Resume** (or `uv run factory resume <run id>`). Resume goes back to the last green commit, keeps the finished features and keeps the run's overrides (`--push`, `--team`, `--coder`, `--stack`, `--test-cmd`, `--no-questions`); it reads `factory.toml` again. |
| A feature is `failed` | Leave it. The factory goes on with the next feature and retries failed ones once at the end if budget remains. |
| A `fix` run ends `needs_input` and the report says the work needs more features | Start a new run with Size `standard` (`--size standard`). Nothing was built, so there is nothing to resume. |
| The run stopped before the Manager finished (Resume refuses) | Start a new run; there is nothing to continue. |
| Coder keeps failing or timing out | Check the `coder` alias in `litellm.yaml` (model name, quota). As a last resort start a new run with `--coder openhands` or `--coder aider`. |
| The browser or the screen process died | A run is its own process and keeps going. Run `uv run factory ui` again; the run is still listed. |

Resume re-applies the overrides the run was started with; it does not take new ones. To change the stack, test command or coder, start a new run. A new run starts again from the original repo, so use Stop and Resume first and a new run only when the stack is wrong.

### Running on a Mac

The factory was built and tested on Windows 11. Saturday's host may be a Mac (Apple Silicon). Everything below was written by reading the code and the docs; **no step has been run on a Mac yet**, so every step is "unverified on macOS" until someone ticks it off in the Mac check. For how the pieces fit, see [ARCHITECTURE.md](ARCHITECTURE.md).

#### Install (once; about 30 minutes, mostly downloads)

1. **Command line tools and Homebrew.** Check `git --version`. If macOS offers to install developer tools, accept. Then install Homebrew from https://brew.sh and put it on the PATH (Apple Silicon: `eval "$(/opt/homebrew/bin/brew shellenv)"`, and add the same line to `~/.zprofile`).
2. **Tools from Homebrew:**
   ```
   brew install git uv node gitleaks tmux
   ```
   - `uv` installs and manages Python for us. You do **not** need `brew install python@3.12`: the project pins Python 3.12 (`requires-python = "==3.12.*"` in `pyproject.toml`) and uv downloads it. (A Homebrew `python@3.12` also works but is not needed.)
   - `node` is for TypeScript or JavaScript targets, and for the TypeScript practice repo.
   - `gitleaks` is optional. Without it the secrets scan still runs its built-in patterns.
   - `tmux` is optional and only used by the OpenHands coder.
3. **The two tools that are not in `pyproject.toml`.** `uv sync` installs only `pydantic`, `openai`, `openhands-sdk` and `openhands-tools` (the OpenHands coder). **Aider** (the default coder) and the **LiteLLM proxy** are separate uv tools:
   ```
   uv tool install "litellm[proxy]"
   uv tool install --python 3.12 aider-chat
   uv tool update-shell
   ```
   Open a new terminal afterwards. `uv tool update-shell` puts `~/.local/bin` on the PATH. The factory finds `litellm` in uv's tool folder first (`factory/cli.py`, `find_litellm`) and `aider` on the PATH, then in uv's tool folder (`factory/coders/aider_coder.py`, `find_aider`). `uv sync` also puts a plain `litellm` without the proxy parts in the project's venv; that one is not enough, which is why the tool install is needed. Check: `litellm --version` and `aider --version` both print a version.
4. **The toolchain for the problem's language.** The factory installs a project's dependencies but not the language. Install these only when the stack is known or likely (formulas from the Mac prep list in 3.12, not run on a Mac):

   | Stack | Install |
   |---|---|
   | Java (Maven or Gradle) | `brew install --cask temurin@21` and `brew install maven`. Gradle projects use their own `gradlew` wrapper, which needs the JDK |
   | Go | `brew install go gotestsum` |
   | .NET | `brew install --cask dotnet-sdk` |
   | Rust | `brew install rustup`, `rustup default stable`, `brew install cargo-nextest` |
   | Ruby | `brew install ruby`, then put it first on the PATH (the system Ruby is old) |

   Check each with its `--version` (`java -version`, `mvn -v`, `go version`, `dotnet --version`, `cargo --version`, `ruby -v`).
5. **Git identity:** `git config --global user.name "<name>"` and `git config --global user.email "<email>"`. To clone a private repo or push, the Mac must already be logged in to GitHub.
6. **Clone the factory.** The runs folder is `../factory-runs`, a sibling of the repo, so clone into a folder whose parent you can write to (for example `~/work/ai-factory`; runs then go to `~/work/factory-runs`):
   ```
   git clone <factory repo url> ai-factory
   cd ai-factory
   git checkout feature/v2      # until v2 is merged to main
   uv sync
   ```
   Check: `uv run python --version` prints Python 3.12.x.
7. **Keys.** `cp .env.example .env`, then open `.env` in an editor and fill in `GROQ_API_KEY` and `OPENROUTER_API_KEY` (or the organisers' keys, see Kickoff step 4). `.env` is git-ignored. Check that `git status` does not list it. Never commit it, never paste it into a chat, a doc or a screen share.

#### Start the factory

```
# terminal 1: keep it running
uv run factory proxy

# terminal 2
uv run factory setup      # clones TinyDB v4.9.0 and prepares the TypeScript practice repo; needs GitHub access
uv run factory ui         # then open http://127.0.0.1:8765/
```

Check the proxy: `curl http://127.0.0.1:4000/health/liveliness`.

Start `factory proxy`, `factory ui` and `factory run` from a terminal where `which node`, `which mvn` and so on work. The factory passes its own PATH on to the test runners. A program started from the Dock or Finder does not see the Homebrew folder.

#### Dry run: prove the machine works

With the proxy running and `factory setup` done:

```
uv run factory eval --only 01-pluck 11-ts-shipping
```

`01-pluck` is the Python/pytest repo (TinyDB), `11-ts-shipping` the TypeScript/Jest one. **Pass:** both rows `full_green` and all hidden tests passing in the table `evals-<timestamp>.md` in the runs folder. Expect 10 to 25 minutes each on slow free models.

To check the factory without the eval scoring, run it directly. These do not score hidden tests, but `verdict: full_green` and exit code 0 prove the machine works:

```
uv run factory run --problem evals/requests/01-pluck.md --repo workspace/tinydb --no-questions
uv run factory run --problem evals/requests/11-ts-shipping.md --repo workspace/ts-shop --no-questions
```

`factory setup` prepares both `workspace/tinydb` and `workspace/ts-shop` (the second needs `npm` on PATH).

#### Mac check: about 30 minutes of hands-on time, on Friday

Run this on the Saturday Mac. Tick each line, and write the result next to it in your own notes. Add the waiting time for the two dry runs (10 to 25 minutes each; only one run can be active at a time, so run them one after the other).

1. **Tools (2 min).** `git --version`, `uv --version`, `node -v`, `npm -v`, `litellm --version`, `aider --version`, `gitleaks version`. All print a version.
2. **Install (3 min).** `uv sync` ends without an error. `uv run python --version` shows 3.12.x.
3. **Unit tests (start now, runs on).** In a spare terminal: `uv run pytest -q`. On Windows the full suite takes 12 to 20 minutes. Start with `uv run pytest -q tests/test_stacks.py tests/test_verifier.py tests/test_ui_server.py tests/test_intake.py tests/test_workspace.py tests/test_cli.py` for a quick result. Any failure that mentions a path, a signal or a process is a Mac finding: copy the output.
4. **Proxy (3 min).** `uv run factory proxy`, then `curl http://127.0.0.1:4000/health/liveliness` answers. Send one real request to each alias (section 5, "At kickoff") and time it.
5. **Setup (3 min).** `uv run factory setup` ends with `passed=<n> failed=0`.
6. **Screen and host check (2 min).** `uv run factory ui`. Open `http://127.0.0.1:8765/` and `http://localhost:8765/`: both load. In another terminal, `curl -i -H "Host: evil.example" http://127.0.0.1:8765/api/runs` answers `403`.
7. **Python dry run (10 to 25 min).** The `01-pluck` command from the dry run above. Verdict `full_green`. After it, `git -C workspace/tinydb branch --list "factory/*"` lists a branch, and `git -C workspace/tinydb status` is still clean.
8. **TypeScript dry run (10 to 25 min; the unit tests in step 3 can run alongside).** The `11-ts-shipping` command. This proves Node, npm and `jest-junit` on the Mac.
9. **Stop leaves nothing behind (5 min).** Start any run from the screen. When the station shows `build`, press **Stop** and confirm. Then run `pgrep -fl "aider|jest|pytest|node"` (ignore `node` processes that belong to other apps). If a factory process is listed, that is the suspected Mac bug (see below): write it down, and stop it with `pkill -f aider` (or the name shown). Then press **Resume** and check that the run continues.
10. **Ctrl+C (3 min).** Start `uv run factory run ...` in a terminal, press Ctrl+C while the coder runs. It should print `interrupted: continue with factory resume <run id>`. Run `pgrep -fl aider` again. Then `uv run factory resume <run id>` continues.
11. **Secrets tool (1 min).** In the factory repo: `gitleaks detect --no-git --source . --report-format json --report-path /tmp/gl.json --exit-code 0`. It must finish without an error (these are the flags the factory uses, `factory/secrets.py`). If your gitleaks version rejects `detect`, nothing breaks: the factory falls back to its built-in patterns. Tell the team.
12. **Only if Java with Gradle is possible:** in any Gradle repo, `ls -l gradlew` shows an `x` in the permissions. The factory runs `./gradlew`; without the execute bit the test run fails with "Permission denied".
13. **Sunset UI registry token (2 min).** Needed when the problem has a web front end and the repo's Sunset UI package comes from a private npm registry: the factory runs `npm install` in the apps it builds. Copy the personal token from the registry and put it in your **home folder's** npm config, never in a project, `.env`, a chat or a doc: `echo "//<registry host>/:_authToken=<your token>" >> ~/.npmrc`. Check: `npm view <package> version --registry https://<registry host>/` prints a version (a 401 means a wrong or expired token). The factory repo itself installs nothing from that registry; only the apps it builds do.
14. **GitHub access for the repo URL (3 min).** The factory clones the repo you paste with the Mac's own git (the agents never touch GitHub), and with Push on it runs `git push <url> factory/<run id>` (never `main`). It turns off git's password prompt, so a repo it cannot reach fails at once with a clone error.
    - Sign git in once: `gh auth login` (GitHub.com, HTTPS, log in with a browser), or add an SSH key to GitHub and use the `git@github.com:org/repo.git` form of the URL.
    - Check read access: `git ls-remote <repo url>` lists branches. Try it on a private repo you can read.
    - Check write access only on a repo you may push to: `git push <url> HEAD:refs/heads/factory-push-test`, then delete it with `git push <url> --delete factory-push-test`.
    - PR, merge and deploy use the `gh` CLI: `gh auth status` must show the account logged in with the `repo` and `workflow` scopes (`gh auth refresh -s workflow` adds the second).
    - Never paste a URL with a token in it (`https://user:token@github.com/...`): the factory hides it in logs and reports, but it stays in the clone's git config.
    - On Saturday, run `git ls-remote <their repo url>` right after the reveal, before pressing Start.

#### Platform notes: what has only run on Windows

The whole factory has only ever run on Windows 11. These are the places where the code branches on the operating system. Each Mac branch was read, not run.

| Where | Windows | macOS and Linux | Read as |
|---|---|---|---|
| `factory/proc.py` `kill_tree`, `run_with_timeout` | `taskkill /T /F` | child started with `start_new_session=True`, then `os.killpg(pid, SIGKILL)` | Correct for the timeout case. See "Suspected bug" below |
| `factory/ui_server.py` `is_pid_alive` (lines 120-136) | `tasklist` | `os.kill(pid, 0)` | Fine. A zombie is avoided because the server polls its own child |
| `factory/ui_server.py` `kill_pid_tree` (lines 164-176) | `taskkill /T /F` | `os.killpg(pid, SIGKILL)`, then `os.kill` | Kills the run's own process group only. See "Suspected bug" |
| `factory/ui_server.py` `_launch` (line 229) | `CREATE_NEW_PROCESS_GROUP` | `start_new_session=True` | Fine: the run leads its own group |
| `factory/stack_setup.py` `_venv_python` (lines 113-114) | `Scripts/python.exe` | `bin/python` | Fine |
| `factory/config.py` (lines 54-75) | accepts drive-letter paths | rejects a `C:\...` path in `factory.toml` with a clear error | Fine. `factory.toml` uses relative paths |
| `factory/stacks.py` `_platform_cmd` (line 362) | `./gradlew` becomes `gradlew.bat` | stays `./gradlew` | Needs the execute bit on `gradlew` |
| `factory/verifier.py` `_resolve_argv0` (line 231) | finds `.cmd` shims such as `npx.cmd` and `gradlew.bat` | plain `shutil.which` | Fine |
| `factory/cli.py` `split_command` (line 139) | non-POSIX split, quotes stripped | `shlex.split` | Fine. The Windows quote caveat in `V2-STATUS.md` does not apply |
| `factory/coders/openhands_worker.py` | PowerShell hint, `os._exit` | bash hint | OpenHands ran live on Windows only. Aider is the default; keep it |

Other differences, all checked by reading:

- **No `shell=True` anywhere.** Every subprocess gets an argument list, so quoting rules differ little between systems.
- **No hard-coded `.exe` or backslash paths** except the Windows branches in the table. Repo paths the factory compares (changed files, test paths) are turned into `/` form first.
- **Line endings.** A Mac clone gets LF. `.gitattributes` pins LF only for the eval assets. The factory's own clones set `core.autocrlf=false` and Aider runs with `--line-endings lf`, so a Mac gives no CRLF diffs. All tracked files in the repo are LF in the index.
- **Case-insensitive disk.** macOS volumes are case-insensitive by default. Two test files that differ only in case would collide. The Test writer refuses to overwrite a file that exists, so this is unlikely.
- **Placeholder text.** The control screen's repo box shows `C:\work\project` as an example. Cosmetic.

**Suspected bug: Stop and Ctrl+C can leave a child process running (macOS and Linux).** Not run, found by reading the code. `run_with_timeout` starts every coder, test run and install in its **own session** (`start_new_session=True`, `factory/proc.py`). That is right for the timeout kill. But Stop in the screen (`kill_pid_tree`) signals only the run process's group, and Ctrl+C in a terminal signals only the foreground group. Neither reaches those separate sessions. So after Stop or Ctrl+C an Aider process (up to 300 s) or a test run (up to 600 s) can keep running and may still write into the run copy. Windows is not affected, because `taskkill /T` follows the parent chain. What to do until it is fixed: after every Stop or Ctrl+C, run `pgrep -fl "aider|jest|pytest|node|mvn|gradle"`, kill anything left with `pkill -f <name>`, and wait for it to be gone before pressing Resume.

**Watch on a Mac:**

- `factory proxy` says "litellm not found": run `uv tool update-shell` and open a new terminal, or `uv tool install "litellm[proxy]"` again.
- Go: `go install` puts `gotestsum` in `~/go/bin`, which is not on the PATH. `brew install gotestsum` (above) avoids this, or add `export PATH="$PATH:$(go env GOPATH)/bin"` to `~/.zprofile`.
- Showing the screen to other laptops with `--host 0.0.0.0`: macOS may ask to allow incoming connections; allow it. Other laptops must use the Mac's IP address. A name like `my-mac.local` gets `403 forbidden host` by design.
- Apple Silicon: `uv sync` pulls the OpenHands packages even if you use Aider. If it fails on one package, that is the first thing to report. The lock file has macOS wheels but it has not been run on a Mac.
- First run of a tool may show a macOS "are you sure you want to open" prompt (for example for a freshly downloaded binary). Run each tool once during the Mac check so there is no prompt on Saturday.

---

Event day, Saturday 12 Dec 2026. Team of 3. (Trial plan: the times in this part are out of date; the organisers' agenda at the top of this guide is the real one.) The factory runs on a teammate's Mac (Aider by default, OpenHands optional) on the event's open models.

**The trial guide starts here.** Section 5 (Mac checklist) still applies to the machine setup. The OpenHands smoke test there decides whether OpenHands or Aider is the coder; v2 defaults to Aider.

**Codebase not in Python?** v2 handles this with stack profiles, section 3.12 (implemented in `factory/stacks.py`). The trial's Verifier, protected-file patterns, right-reason check, Analyst and Test Writer were pytest-specific; the profiles replace them.

**The point:** build a small, boring, deterministic "software factory" on site. A Python script runs 7 agents in a fixed order. A test runner (not an LLM) decides green. Git checkpoints make every failure cheap. Every model call goes through one OpenAI-compatible proxy. By **12:00** the factory must take one trivial feature request end to end. Everything after that is making it pass more often and look better.

This guide describes the trial factory we built on Wednesday and Thursday (TinyDB as the target, Python 3.12, free models). It scored 29/29 hidden tests on 4 requests (section 6). You will rebuild it on site, mostly without reusing its code. Use Claude Code to write the code. The design, the settings and the lessons below are what you carry over. The guide and the code are current; the files under `docs/superpowers/` (specs, plans) are historical design notes and may differ.

**Top 3 lessons, read these if nothing else:**
1. The **Reviewer**, not the Coder, was the bottleneck, and its demands were partly wrong. Use the strongest available model for it and cap its rejections at 1-2 (a proposal, not in the trial code), then ship the green work.
2. A **right-reason check** on the generated tests caught a broken test file live. Keep it.
3. Free-model **latency and stalls** are real. Start with a 300 s coder timeout and a whole-run budget, then measure a real call and adjust.

---

## 1. The design in one picture

```
feature request (.md)
      |
 [1 Analyst]  tree + symbol index + 1 cheap LLM summary  -> CONTEXT.md (cached by git HEAD)
      |
 baseline: run ALL existing tests; if red -> stop "baseline_red"
      |
 [2 Planner]  JSON plan, validated                        -> plan.json (<= 6 small tasks)
      |
 [3 Test Writer]  new tests that must FAIL for the RIGHT reason -> commit "factory: tests"
      |
      +--------------------------------------------------------------+
      |                                                              |
 [4 Coder]  (OpenHands / Aider) edits source, one call per task      |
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
      |  (PROPOSED for Saturday: also full_green after 1-2 rejections. Trial code loops on
      |   rejection until fix_loop_cap 5, then `partial`)
 final reset to last checkpoint, report.md

 [7 Reporter] separate background process, writes status.json every 60 s
 Every LLM call (all agents, Aider, OpenHands) -> ONE proxy (LiteLLM) -> event models
```

Loop cap: 5. One loop = Coder over all tasks, then one Verifier run. Whole-run budget: 40 minutes.

### The 6 rules that made it work

1. **Deterministic orchestrator.** Plain Python, fixed order, no LLM decides what runs next. Agents only fill in text or code.
2. **Only the Verifier decides green.** It reads the junit XML, never the console text. A crash, timeout, empty report or odd exit code means red.
3. **Pre-existing tests are read-only.** Any change to a test file, `conftest.py`, pytest config, or any added `skip`/`xfail` is reverted and counted as a failed loop.
4. **Git checkpoint per green state, and revert.** The working copy is always left at the last verified checkpoint. Any worse state is `git reset --hard` plus `git clean -fd`.
5. **Every model call goes through one proxy.** One base URL and one alias per role (`planner`, `reviewer`, `cheap`, `coder`). Swapping models on site is a one-file edit. Usage and rate limits are visible in one place.
6. **Everything that is not the Verifier is best-effort.** Reporter, Reviewer and test-revision failures are logged and skipped; they never decide a verdict or crash the run.

---

## 2. Build order with time boxes, per developer

Milestone that matters: **12:00, one trivial feature request goes request to green commit, end to end.**

Suggested split (kickoff and planning happen before the 10:30 build window opens):

| Time | Dev 1: pipeline | Dev 2: agents | Dev 3: quality |
|---|---|---|---|
| 9:00-9:45 kickoff | Note the codebase language, size, test command. Start the proxy with the event endpoint and model names. | Note model names, context sizes, rate limits. Read the skills pack. | Note the status-trigger format and how feature requests are given. Pull the standards. |
| 9:45-10:30 plan | Agree interfaces: plan JSON schema, `TestResult`, events. Repo and `uv` project skeleton. | Draft the Planner prompt and schema; try it by hand on the real repo. | Write the first standards checklist from the organisers' standards. Write 3 own feature requests (easy, medium, multi-file). |
| 10:30-12:00 skeleton | Orchestrator (straight line, no loop yet), workspace helpers, Verifier (junit). | Analyst (tree + symbols, no LLM yet), Planner with JSON retry, Coder adapter and prompt (Dev 1 wires it in). | Standards file, request runner script, event log. Check how the Coder behaves on the real repo. |
| **12:00 milestone** | Trivial request ends in a green commit. | Same run, prompts good enough for 1 file. | Verify the run from a clean checkout. |
| 12:00-1:30 make it pass | Fix loop, checkpoint + revert, protected files, right-reason check in the Verifier, timeouts, run budget. | Test Writer and its repair loop (uses Dev 1's right-reason check); Coder feedback prompt. | Run own requests, record failures, tell Dev 1/2 which traps hit. |
| 1:30 | **Checkpoint push** (everyone commits and pushes whatever is green). | | |
| 1:30-3:00 quality | Cost counters, mid-run test revision, clean-checkout script. | Analyst cache and LLM summary; tune prompts on the failures Dev 3 logged. | Reviewer vs checklist (with the rejection cap), Reporter on status triggers, UI page, eval runner. |
| 3:00-3:25 dry runs | Run from a clean clone on the Mac. | Fix prompt regressions only. | Run all own requests, fill the results table. |
| 3:25 | Final commit and push. | | |
| 3:30 | **Code freeze.** | | |

### Minimal version first (skip these until the milestone works)

| Part | Minimal version | Skip until it works |
|---|---|---|
| Orchestrator | Straight line: analyst, plan, coder once, verify, commit | Loop cap, revert, run budget, reporter process, mid-run revision |
| Verifier | `pytest --junitxml`, parse passed/failed, crash is red | Right-reason classifier, lint, protected-files diff scan |
| Git helpers | `commit_all`, `reset_hard`, `head`, `diff` | Ignore rules, snapshot checks |
| Analyst | File tree + `ast` public symbols, no LLM | LLM summary, cache |
| Planner | One call, JSON validated, 1-2 tasks | JSON retries |
| Test Writer | One call writes `tests/test_factory_*.py` | Repair loop, mid-run revision |
| Coder | OpenHands if the Mac smoke test passed, else Aider (flags in 3.7; Aider is the simplest to get working) | The other coder |
| Reviewer | Skip, always approve | Real review loop |
| Reporter | Write `status.json` once at the end | Background process, UI |
| Eval runner | A shell loop over your own requests | Scoring table, hidden-test copy-in |

---

## 3. Each part, minimal spec

Settings that worked, the exact trial `factory.toml` (unknown keys are rejected, `extra="forbid"`, so a typo fails loudly instead of being ignored):

```toml
runs_root = "../factory-runs"      # sibling of this repo; override with env FACTORY_RUNS_ROOT
target_repo = "workspace/tinydb"
proxy_url = "http://127.0.0.1:4000"
proxy_key = "sk-factory-local"
coder = "aider"              # "openhands" or "aider"
fix_loop_cap = 5
test_writer_repairs = 2
test_revision_after_loops = 2
json_retries = 3
reporter_interval_s = 60
coder_timeout_s = 300
run_budget_s = 2400          # whole-run wall-clock budget (40 min)
test_timeout_s = 600         # one pytest run (baseline, verify, scoring)
test_cmd = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
lint_cmd = []
checklist = "checklists/standards.md"
```

Relative paths resolve against the settings file's folder. Run folders go to a **sibling** of the repo (`../factory-runs`), never inside it. Reject a drive-letter path on macOS (it would become a relative path and put runs inside the repo).

**Dependencies (trial `pyproject.toml`):**
- Python 3.12 (`>=3.12,<3.13`); `pydantic>=2`; `openai>=1.50` (client for the proxy); `pytest` for the target (add `pytest-cov` only if the target's pytest config needs it; TinyDB's does).
- OpenHands: `openhands-sdk==1.67.0` and `openhands-tools==1.67.0`. Imports used: `from openhands.sdk import LLM, Agent, Conversation, Tool`, `from openhands.sdk.context.condenser import LLMSummarizingCondenser`, `from openhands.tools.file_editor import FileEditorTool`, `from openhands.tools.terminal import TerminalTool`. `psutil` is imported best-effort by the worker (to kill leftover children) and arrives with OpenHands.
- Aider and LiteLLM are separate uv tools (section 5), not project dependencies.

### 3.1 Orchestrator (Dev 1)

- **In:** request `.md`, settings. **Out:** a verdict, final sha, `events.jsonl`, `report.md`.
- **Verdicts:** `full_green`, `partial` (some checkpoint moved), `no_progress`, `baseline_red`, `error`.
- **CLI exit codes (trial):** 0 for `full_green` and `partial`; 2 for `no_progress` (with a stderr warning, so a script can tell "nothing delivered" from a crash); 1 for everything else. A `--repo` flag overrides the target for one run.
- Work in a **throwaway clone** (3.3). Record the pristine repo's HEAD and `git status` before and after; a change means verdict `error`.
- Order: analyst, baseline run (red means stop), plan, Test Writer, commit "factory: tests", loop.

Loop logic:

```
checkpoint = tests_commit ; best_new = passing new tests at that point ; rejections = 0
for loop in 1..cap:
    if elapsed > run_budget: break                                 # also checked between tasks
    for task in plan.tasks: coder.run(task, plan, repo, feedback)  # budget check between tasks
    if protected_violations(repo, tests_commit): reset(checkpoint); feedback = violations; continue
    r = run_tests(...)
    old_ok = not r.crashed and baseline.passed <= r.passed       # no pre-existing test lost
    if old_ok and lint_ok and new_passed(r) >= best_new:
        if tree changed: checkpoint = commit("factory: green after loop N")
        best_new = new_passed(r)
        if r.all_green:
            review = reviewer(diff vs base)          # trial: LLM error => full_green, unapproved
            if approved or rejections >= REVIEW_CAP: verdict = full_green; break   # REVIEW_CAP = 1 or 2: PROPOSED
            rejections += 1; feedback = "Reviewer requires: ..." ; continue
        feedback = summarize_failures(r)
    else:
        feedback = summarize_failures(r); reset(checkpoint)       # revert-to-green
reset(checkpoint) at the end        # tree is ALWAYS a verified checkpoint
```

`REVIEW_CAP` is **PROPOSED for Saturday, not in the trial code**: the trial loops on every rejection until `fix_loop_cap` (5) and then ends `partial`. It is the change the eval results say to make (section 6).

Rules that matter:
- **Checkpoint only when the tree changed** since the last checkpoint. No empty commits per loop.
- **Run budget:** a wall-clock budget (trial: 2400 s) checked before each loop and between Coder tasks. Over budget: the half-applied work is discarded by the final reset and the run stops. The verdict is `partial` if a checkpoint moved. 04-read-only ended this way with all hidden tests passing.
- **Mid-run test revision, once:** after loop >= 2, if old suite green, `new_passed == 0`, the Coder changed source, and revision not used yet: reset to checkpoint, ask the Test Writer to rewrite only its own files (given failures and the Coder's diff), re-run. Accept only if the tests collect, all baseline tests still pass, the revision has **at least as many new tests** as before, and it adds **no skip/xfail marker**; commit "factory: tests revised" and that becomes the new protected base. Otherwise reset and carry on. Use it at most once. An LLM error during the revision just means "rejected".
- **Never mask the real error.** Wrap the loop; on any exception try `reset_hard(checkpoint)`, log if that fails, then re-raise the original.
- **Reporter and status writing are best-effort.** Wrap every call; log a `reporter_error` event and carry on.
- Final report warns if there were no valid new tests, or green but never approved.

**Event log (`events.jsonl`, one JSON object per line).** Every event has `ts`, `agent`, `kind`. `llm_call` adds `alias, prompt_tokens, completion_tokens, latency_s, ok` (and `error` on failure; Aider's call adds `source="aider"`). The reporter and evals rely on these orchestrator kinds: `run_start, baseline, plan, tests_written, tests_wrong_reason, loop_start, coder, verify, checkpoint, revert, review, review_unavailable, tests_revised, tests_revision_rejected, budget_exceeded, reset_failed, reporter_error, run_end`. Key fields: `loop`; `passed/failed/crashed` on `verify`; `approved/required_changes` on `review`; `timed_out/log_tail` on `coder`; `verdict` on `run_end`.

### 3.2 Verifier (Dev 1)

- **In:** repo, test command, junit path, timeout (`test_timeout_s`, 600 s, applied to every pytest run). **Out:** `TestResult(passed, failed, crashed, output, failures)`.
- Run `[*test_cmd, "--junitxml=<abs path outside repo>"]`, `cwd=repo`, timeout, capture output. Delete any stale junit file first.
- **Crash (never green)** if: timeout, command cannot start, exit code not in {0, 1}, junit missing or empty, junit unparseable, or exit 1 with no failures in the XML.
- Test id = `classname::name`. `<failure>` or `<error>` means failed; `<skipped>` counts as neither.
- `failures[id]` = `"<ExceptionType>: <message>"`. Take the type from the last line of the element text (`path:line: ExcType`) because pytest omits it for plain `assert`. A message starting with `failed on setup with` becomes `SetupError:`, and `failed on teardown with` becomes `TeardownError:`, so fixture errors never look like a missing feature.
- **Right-reason check** for new tests before the Coder runs: OK if the type is one of `AttributeError, ImportError, ModuleNotFoundError, NameError, NotImplementedError, AssertionError`, or the text has `DID NOT RAISE`, or it is a `TypeError` whose message contains a signature hint (`unexpected keyword argument`, `positional argument`, `required positional`, `takes `, `missing `). Anything else (including `SetupError`, `TeardownError`) means the test itself is broken.
- **Protected violations** (diff against the tests commit; ignore `__pycache__/` and `*.pyc`/`*.pyo`):
  - changed path has a `tests`, `test` or `testing` directory in it (the trial protects exactly `tests/`, `test/`, `testing/`; adding `spec/` for targets that use it is a recommendation), or basename matches `test_*.py`, `*_test.py`, `conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`;
  - `pyproject.toml` whose `[tool.pytest]` table (or any subtable) changed (or cannot be parsed);
  - added line matching `pytest.mark.skip|pytest.mark.xfail|pytest.skip(|@unittest.skip`.
- Child env: drop every variable ending in `_API_KEY`.

### 3.3 Git workspace helpers (Dev 1)

| Helper | What it does |
|---|---|
| `create_run` | `git clone -c core.autocrlf=false <src> <run>/repo`; remove `origin`; set `core.autocrlf false`, `user.name factory`, `user.email factory@localhost`; append `__pycache__/`, `*.pyc`, `*.pyo`, `.pytest_cache/` to `.git/info/exclude` |
| `commit_all` | `add -A`, `commit --no-verify --allow-empty -m`, return sha |
| `reset_hard` | `reset --hard <sha>` then `clean -fd` |
| `changed_files` | `diff --name-only --no-renames -z <base>` plus untracked (`ls-files --others --exclude-standard -z`). `--no-renames` reports both old and new path of a moved test |
| `diff_text` | `add -N` untracked files, then `git diff <base>` |
| `snapshot` | `(HEAD, status --porcelain)` for the pristine check |

Run git with `encoding="utf-8", errors="replace"`. Keep run directories **outside** the target repo and away from hidden tests and secrets.

### 3.4 Analyst (Dev 2)

- **In:** repo. **Out:** `CONTEXT.md` text.
- Deterministic part: `git ls-files`, then each non-test `.py` file's public classes, methods and signatures via `ast` (cap about 300 lines, list unparsable files).
- One cheap LLM call turns that into at most 15 lines: conventions, layout, **exact test command**. Cache as `<git HEAD sha>.md`.
- Non-Python target: use `ctags` or a regex index instead of `ast`.

### 3.5 Planner (Dev 2)

- **In:** request, context. **Out:** validated plan, one JSON object. Call through the proxy, strip code fences, validate with Pydantic, retry up to 3 times telling the model the validation error.
- **Small-task rule (in the prompt):** at most 6 tasks, each touching 1-2 source files; no test files in any task's `files`; paths relative to repo root, forward slashes, no `..`, no drive letters; never ask questions, record guesses in `assumptions`.

```json
{
  "summary": "string",
  "acceptance_criteria": ["concrete, checkable behaviour (at least 1)"],
  "tasks": [{"id": "t1", "description": "string", "files": ["src/x.py"]}],
  "test_plan": ["what the tests should verify"],
  "assumptions": ["string"]
}
```

### 3.6 Test Writer (Dev 2)

It reuses the `planner` alias (no separate alias).

- **In:** plan, context, optional feedback. **Out:** JSON `{files: [{path, content}]}`; files written to the repo with LF endings.
- Paths: under `tests/`, named `test_factory_<topic>.py`, new and unique.
- **Prompt insists on:**
  - test only the acceptance criteria and test plan, not internals;
  - **lazy-import rule:** symbols that already exist may be imported at module top; any NEW symbol (function, class, module) is imported **inside each test function**, so the file always collects before the feature exists and each test fails on its own;
  - every test must fail **only because the feature is missing**. Call existing code exactly as the context and existing tests do, and check argument types (class vs instance). No error may come from the test's own setup;
  - deterministic: no network, no sleep, no time, `tmp_path` for files; one behaviour per test.
- **Validation loop (orchestrator):** write, run the full suite, find new test ids by module name. Accept only if collected (not crashed), new tests exist, and every failed new test passes the right-reason check. Otherwise delete the files and ask again with feedback (the wrong-reason list, or the failure summary). Max 1 + 2 attempts, then continue with zero new tests and flag it in the report.
- **Revision prompt (mid-run):** its own files, the failures and the Coder's capped diff; it returns every owned file in full and must not weaken the assertion that checks the required behaviour.

### 3.7 Coder adapter (Dev 2 writes adapter and prompt, Dev 1 wires it into the orchestrator)

Interface: `run(task, plan, repo, feedback) -> CoderResult(ok, timed_out, log_tail)`. The orchestrator ignores `ok`; the Verifier decides.

**Coder prompt:** task, goal, acceptance criteria, files; rules: never touch test files, `conftest.py` or pytest config, no new test files; minimal change in existing style; no `git commit`/`reset`; stop with a one-line summary. Last loop's failure feedback is appended.

**Aider (worked in the trial; the simplest to get working).** Run in `cwd=repo` with stdin closed, whole process tree killed on timeout (`coder_timeout_s` = 300). Exact argument list from `factory/coders/aider_coder.py`, in order (`<proxy_url>` = `http://127.0.0.1:4000`):

```
aider
  --model openai/coder
  --openai-api-base <proxy_url>/v1
  --openai-api-key <proxy_key>
  --yes-always
  --no-auto-commits
  --no-check-update
  --no-show-model-warnings
  --no-analytics
  --no-gitignore
  --line-endings lf
  --map-tokens 1024
  --edit-format diff
  --message-file <tmp>/prompt.md
  <each file of the task>
```

- `--no-gitignore` stops Aider editing the tracked `.gitignore`; `--line-endings lf` stops CRLF on Windows; `--no-auto-commits` leaves commits to the orchestrator. Add `.aider*` to the clone's `.git/info/exclude`.
- Env: `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`, no `*_API_KEY` variables.
- Aider bypasses your LLM client, so parse `Tokens: N sent, M received` from its **full output** and log it as an `llm_call` event (the trial does; otherwise the token counter undercounts).
- Install needs Python 3.12: `aider-chat` on PyPI requires Python below 3.13 (checked against PyPI), hence `uv tool install --python 3.12 aider-chat`.

**OpenHands (primary on Saturday; verify on the Mac first).** Run it in a child process from the project root: `python -m <worker> --repo DIR --prompt-file FILE`, env `LLM_MODEL=litellm_proxy/coder`, `LLM_BASE_URL=<proxy url, no /v1>`, `LLM_API_KEY=<proxy key>`.

- Tools: `TerminalTool` and `FileEditorTool` only. Conversation with `max_iteration_per_run=30`.
- LLM settings: `capability_overrides={"supports_prompt_cache_key": False}` (providers reject `prompt_cache_key`), `max_output_tokens=2048`, `max_message_chars=6000`. Those two were for a free 8k-token/minute cap.
- **Limits are env vars, so you relax them on site without a code edit:** `OPENHANDS_MAX_ITERATIONS` (30), `OPENHANDS_MAX_OUTPUT_TOKENS` (2048), `OPENHANDS_MAX_MESSAGE_CHARS` (6000), `OPENHANDS_CONDENSER_EVENTS` (14). Unset or blank means the default; a non-positive or non-integer value is an error.
- Compact system prompt: "call only tools terminal, file_editor, finish; never view a whole large file, locate lines first, then `view_range`; small edits; finish with a one-line summary". It names the shell: PowerShell with `Select-String` on Windows, `bash` with `grep -n` elsewhere.
- Condenser: `LLMSummarizingCondenser(max_size=14, keep_first=2)`. Bound `conversation.close()` to 20 s in a thread, kill leftover children, `os._exit(code)` at the end (Windows hang; harmless on Mac). Exit 0 only if the final state is `finished`.
- Mac: terminal uses `tmux` if installed (`brew install tmux`), else a subprocess backend. (Unverified on macOS: the trial ran OpenHands only on Windows, and only the adapter was unit-tested, not the worker.)

### 3.8 Reviewer (Dev 3)

- **In:** diff vs the base commit (before the tests commit), checklist, plan summary, acceptance criteria. **Out:** `{"approved": bool, "required_changes": [..]}`.
- Prompt: strict; judge only the diff; approve only if every checklist item and every criterion holds; when rejecting, one concrete change per entry naming file and fix; empty list when approved; JSON only.
- **Cap rejections at 1-2: PROPOSED for Saturday** (the trial code keeps looping on rejection until `fix_loop_cap` 5, then ends `partial`). After the cap, a green tree ships; the report line for it is `WARNING: tests were green but the reviewer never approved`.
- **Use the strongest available model for the Reviewer.** On 02 its demands were partly wrong and contradictory: loop 2 asked to add `not_between`, loop 3 asked to remove it, and some replies reasoned themselves in circles ("wait ... my previous thought was wrong").
- **The trial checklist (`checklists/standards.md`) had five items:** type hints, docstrings, no stray prints, *tests for new behaviour*, follow existing style. The Coder may not write tests, so the tests item caused the "add a test" rejections on 02 and 03 and burned loops. **Leave it out** (the Test Writer owns tests) and keep only items the Coder can satisfy. Replace the rest with the organisers' standards.
- Wrap the call so a transient LLM error does not turn the run into `error` (trial: the run ships as green, unapproved). Cap the diff (trial: 20,000 characters) and append a visible `[diff truncated: N more characters not shown]` marker, so the reviewer can tell.

### 3.9 Reporter / status (Dev 3)

- Separate process: `python -m factory.reporter <run_dir> --interval 60 --runs-root <dir>`. Every interval it reads `events.jsonl` and atomically rewrites `status.json` (run dir) and `latest-status.json` (runs root). It writes once more after `run_end`, then exits. Catch any exception in the loop and try again.
- Status fields: `run_id, stage, loop, elapsed_s, tokens, llm_calls, rate_limited, last_event, verdict`.
- Atomic write: `file.<pid>.tmp` then `os.replace`. Stop it with a process-tree kill after the orchestrator writes one final snapshot itself.
- Final `report.md`: verdict, loops, new tests passed/total, reviewer approved, final sha, tokens, LLM calls, 429 count, wall time, plan summary, test-quality lines, failing tests, warnings.
- UI: one static `index.html` that polls the latest status served from `127.0.0.1`. Only after everything else works.
- **Status triggers:** the event may ask for status on a trigger (format unknown, see section 7). Keep the reporter a pure reader of `events.jsonl` so any trigger format only needs a thin wrapper.

### 3.10 Eval runner (Dev 3)

- Keep your own feature requests in `evals/requests/NN-name.md` and hidden tests in `evals/hidden_tests/NN-name/` (never in the working clone).
- For each request: fresh run, then **after** the run copy the hidden tests into `tests/hidden/` of the run clone (do not commit), run the full suite, count passes where the junit classname starts with `tests.hidden.`. Score even if the pipeline ended in `error`; a crash in one request must not zero the row or stop the rest.
- Row: request, verdict, hidden passed/total, suite green, loops, tokens, wall seconds, `infra` flag.
- `infra` = the run ended in `error`/`no_progress` and the events or coder output show 429, 504, timeout or "request too large"; report those separately. Recommended: one shared rate-limit regex for events (the trial also scans coder output with a broader `_CODER_INFRA` pattern).
- Write the results file after every row, and again on Ctrl-C.

### 3.11 Proxy (Dev 1)

The exact trial `litellm.yaml`. It has no secrets: keys come from the environment, and the master key is a local dummy that is only safe because the proxy binds `127.0.0.1`.

```yaml
model_list:
  # Planner, reviewer and cheap run on Groq's free tier (8,000 tokens/minute per model).
  - model_name: planner
    litellm_params:
      model: groq/openai/gpt-oss-120b
      api_key: os.environ/GROQ_API_KEY
  - model_name: reviewer
    litellm_params:
      model: groq/qwen/qwen3.8-27b
      api_key: os.environ/GROQ_API_KEY
  - model_name: cheap
    litellm_params:
      model: groq/openai/gpt-oss-20b
      api_key: os.environ/GROQ_API_KEY
  # Coder requests are too big for Groq's 8k TPM cap: OpenRouter free tier.
  - model_name: coder
    litellm_params:
      model: openrouter/nvidia/nemotron-3-ultra-550b-a55b:free
      api_key: os.environ/OPENROUTER_API_KEY
  # Fallback aliases (used only through router_settings.fallbacks below).
  - model_name: coder-fallback
    litellm_params:
      model: groq/openai/gpt-oss-120b
      api_key: os.environ/GROQ_API_KEY
  - model_name: openrouter-fallback
    litellm_params:
      model: openrouter/nvidia/nemotron-3-ultra-550b-a55b:free
      api_key: os.environ/OPENROUTER_API_KEY

litellm_settings:
  num_retries: 5
  request_timeout: 120

router_settings:
  fallbacks:
    - coder: ["coder-fallback"]
    - planner: ["openrouter-fallback"]
    - reviewer: ["openrouter-fallback"]
    - cheap: ["openrouter-fallback"]

general_settings:
  master_key: sk-factory-local
```

For an OpenAI-compatible event endpoint, each entry looks like this (the key is read from the environment):

```yaml
  - model_name: coder
    litellm_params:
      model: openai/<event-model-name>
      api_base: <event url>/v1
      api_key: os.environ/EVENT_API_KEY
```

On site, replace each `model:` and add the event `api_base`. All four aliases may point at the same open model; the point is the alias indirection.

Start: `litellm --config litellm.yaml --host 127.0.0.1 --port 4000` with the keys in the environment, in its own terminal. Check `GET /health/liveliness` before any run. (The trial's `uv run factory proxy` also reads `.env`.)

### 3.12 Language-agnostic build (Dev 1 + Dev 2, at kickoff)

**Implemented in `factory/stacks.py`** (built-in profiles for every row of the tables below; `factory run` detects the stack, or takes `--stack` and `--test-cmd`). The tables are kept as the reference the profiles were built from. Only Python/pytest and Jest are exercised by the evals; the others are unit-tested but unproven, so on those stacks check the first baseline run by hand.

The loop, checkpoints, proxy, Planner, Reviewer and Coders are language-neutral; five pieces of the trial are Python-specific (Verifier, protected-file patterns and skip scan, right-reason classifier, Analyst, Test Writer) and need a per-language **profile**, so build them from the start as "read the profile", not "pytest". A profile is a small dict in the settings: `test_cmd` (with a `{junit}` placeholder for the report path), `junit_glob`, `install_cmd`, `test_globs`, `skip_regex`, `missing_regex`, `factory_prefix`. Replace the trial's `test_cmd` list with it.

**A. Run and report.** `<abs>` = an absolute path outside the repo. Delete stale reports before every run (for the directory-based runners, the whole report directory).

| Language / runner | Test command that writes JUnit XML | Report lands in | Reporter install | Baseline deps command |
|---|---|---|---|---|
| Python, pytest | `python -m pytest -q -p no:cacheprovider --junitxml=<abs>` | `<abs>` | built in | `uv sync` or `pip install -e .` plus the test requirements |
| JS/TS, Jest | `JEST_JUNIT_OUTPUT_FILE=<abs> npx jest --ci --reporters=default --reporters=jest-junit` | `<abs>` (default without the variable: `junit.xml` in the cwd) | `npm i -D jest-junit` | `npm ci` |
| JS/TS, Vitest | `npx vitest run --reporter=junit --outputFile=<abs>` (always pass `--outputFile`) | `<abs>` | built in | `npm ci` |
| Go | `gotestsum --junitfile <abs> -- ./...` | `<abs>` | `go install gotest.tools/gotestsum@latest` | `go mod download` |
| Java, Maven | `mvn -q test` | `target/surefire-reports/TEST-*.xml` (one file per class; parse all) | built in (Surefire) | `mvn -q -DskipTests install` |
| Java, Gradle | `./gradlew test` (use `cleanTest test` so an up-to-date task does not skip the run) | `build/test-results/test/*.xml` | built in | `./gradlew build -x test` (unverified) |
| C# / .NET | `dotnet test --logger "junit;LogFilePath=<abs>"` | `<abs>` | `dotnet add <test project> package JUnitXml.TestLogger` | `dotnet restore` |
| Rust, nextest | `cargo nextest run --profile ci` | `target/nextest/ci/junit.xml` | `.config/nextest.toml`: `[profile.ci.junit]` `path = "junit.xml"`; install nextest | `cargo fetch` (unverified) |
| Ruby, RSpec | `bundle exec rspec --format RspecJunitFormatter --out <abs>` | `<abs>` | Gemfile: `gem "rspec_junit_formatter", require: false` | `bundle install` |

**B. Protect and classify.** Patterns and failure texts here are typical values, not doc-checked; confirm each against the real repo at kickoff.

| Language | Test files to protect (plus any file under a test directory) | Skip / disable markers to reject in added lines | Typical "feature missing" failure text |
|---|---|---|---|
| Python | `test_*.py`, `*_test.py`, `conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`, pytest tables in `pyproject.toml` | `pytest.mark.skip`, `pytest.mark.xfail`, `pytest.skip(`, `@unittest.skip` | `AttributeError`, `ImportError`, `NameError`, `NotImplementedError`, `AssertionError`, `DID NOT RAISE` |
| JS/TS | `*.test.{js,jsx,ts,tsx}`, `*.spec.*`, `__tests__/`, `jest.config.*`, `vitest.config.*`, `package.json` `jest` key | `.skip(`, `xit(`, `xdescribe(`, `xtest(`, `.todo(`, `.only(` | `is not a function`, `Cannot find module`, `is not defined`, ts-jest/tsc `Property 'x' does not exist` |
| Go | `*_test.go`, `testdata/` | `t.Skip(`, `t.Skipf(`, `t.SkipNow(` | build error `undefined: X`, `has no field or method`, `not enough arguments`; or a test `want ... got` |
| Java | `src/test/**`, `*Test.java`, `*Tests.java`, `*IT.java`, Surefire/Gradle test config in `pom.xml` / `build.gradle*` | `@Disabled`, `@Ignore`, `assumeTrue(`, `<skip>`/`skipTests` | compile error `cannot find symbol`, `package ... does not exist`; `NoSuchMethodError`; `AssertionFailedError` |
| C# | `*Tests.cs`, `*Test.cs`, `*.Tests/`, test `.csproj` | `Skip =`, `[Ignore]`, `[Skip]` | `CS1061 ... does not contain a definition for`, `CS0103 The name ... does not exist`, `NotImplementedException` |
| Rust | `tests/`, `#[cfg(test)]` blocks inside `src/` (diff-scan those lines too) | `#[ignore]` | `E0425 cannot find`, `E0599 no method named`, `not yet implemented` (`todo!()`) |
| Ruby | `spec/`, `*_spec.rb`, `.rspec`, `spec_helper.rb` | `skip`, `xit`, `xdescribe`, `pending`, `:skip` | `NoMethodError`, `uninitialized constant`, `NotImplementedError` |

**How each of the five pieces becomes language-neutral**

- **Verifier:** run the profile's command, parse the JUnit file(s) with the same rules as 3.2 (crash means red, never green; missing, empty or unparseable report means crash; `<skipped>` counts as neither). A **compile or build failure** (Go, Java, TS, C#, Rust) is red: it often yields no XML, which the crash rule already covers; check by hand how each runner reports one.
- **Protected files:** the profile's `test_globs` plus "any file under a test directory" (`test`, `tests`, `testing`, `spec`, `__tests__`, `src/test`); the profile's `skip_regex` on added lines, as in the trial's skip scan.
- **Right-reason check:** match the profile's `missing_regex`. A compile error that names the **new** symbol is the right reason (Go `undefined: X`, Java `cannot find symbol`, TS `Property 'x' does not exist`); a compile error about anything else is a broken test. If the classifier cannot decide, fall back to the one mid-run test revision (3.1) instead of looping.
- **Analyst:** `git ls-files` plus ripgrep or `universal-ctags` (multi-language) in place of Python `ast`, same ~300-line cap. At kickoff it **detects the language and picks the profile** from the manifest: `package.json`, `go.mod`, `pom.xml` / `build.gradle*`, `pyproject.toml` / `requirements*.txt`, `Cargo.toml`, `*.csproj`, `Gemfile`. It also reports one existing test file as the example.
- **Test Writer:** follow the repo's own layout and naming, copying the example test file the Analyst reports; add a fixed `factory_` prefix to the file name (`factory_pluck_test.go`, `FactoryPluckTest.java`, `factory_pluck.test.ts`) so its files are identifiable. Replace "pytest" and the lazy-import rule in the prompt by the language's equivalent (late import or a reference inside the test body where the language allows it; otherwise accept that a missing symbol is a compile error and use the right-reason rule above).

**Kickoff step (9:00-9:45):** detect the language, pick the profile, run the baseline dependency command and then the baseline test command once by hand, confirm a JUnit XML file appears at the expected path (open it, look at the test names and a failure message), then fill the profile into the settings. If no JUnit file appears, fix that before anything else: the whole Verifier rests on it.

**Mac prep before Saturday** (formulas and casks checked on formulae.brew.sh; not run on a Mac):
- Node: `brew install node` (check `node -v`; older lines are `node@24`, `node@22` is deprecated)
- Go: `brew install go`, then `brew install gotestsum`
- JDK: `brew install --cask temurin@21`
- Python 3.12: `brew install python@3.12` (or `uv python install 3.12`, section 5)
- .NET: `brew install --cask dotnet-sdk`; Rust nextest: `brew install cargo-nextest` (needs a Rust toolchain via rustup, unverified)
- Analyst tools: `brew install ripgrep universal-ctags`
- Reporters you can pre-install: `npm i -D jest-junit` (per project, so at kickoff), `dotnet add package JUnitXml.TestLogger` (per project, at kickoff). Maven and Gradle need nothing extra.

Sources: pytest https://docs.pytest.org/en/stable/how-to/output.html · jest-junit https://github.com/jest-community/jest-junit · Vitest https://vitest.dev/guide/reporters.html · gotestsum https://github.com/gotestyourself/gotestsum · Surefire `reportsDirectory` https://maven.apache.org/surefire/maven-surefire-plugin/test-mojo.html · Gradle https://docs.gradle.org/current/userguide/java_testing.html · JUnitXml.TestLogger https://github.com/spekt/junit.testlogger · nextest https://nexte.st/docs/machine-readable/junit/ · rspec_junit_formatter https://github.com/sj26/rspec_junit_formatter · Homebrew https://formulae.brew.sh/. Not doc-checked (unverified): the `TEST-*.xml` file-name pattern, Gradle `cleanTest`, `vitest run`, Gradle/Rust/.NET baseline commands, all of table B, and how each runner reports a compile failure.

---

## 4. Traps we hit in the trial (the 15 that matter on Saturday)

| # | Trap | Symptom | Fix |
|---|---|---|---|
| 1 | **Reviewer rejects over and over** | Features green in loop 1-2, but runs take 5 loops (02) or hit the run budget (04) because the Reviewer keeps finding standards issues, some the Coder cannot fix (tests) | Use the strongest model for the Reviewer; cap rejections at 1-2 then ship green work (PROPOSED, not in the trial code); drop checklist items the Coder cannot satisfy (tests); set a run budget |
| 2 | Generated tests fail for the wrong reason (Test Writer passed a `MemoryStorage()` instance where the library wants the class) | All new tests fail with `'MemoryStorage' object is not callable`; the Coder can never pass them | Right-reason check on the first run of the new tests; send the wrong-reason list back for repair (2 repairs). Prompt: "check argument types, class vs instance". Caught live on 01-pluck; repair worked |
| 3 | Frozen bad tests | Coder's code is right, new tests stay 0/N for all loops | One mid-run revision (3.1). Accept it only if the tests collect, baseline stays green, the new-test count does not drop and no skip/xfail was added |
| 4 | Test Writer top-level imports of the new symbol | Collection error, whole file crashes, all tests count as one crash | Lazy-import rule: new symbols imported inside each test function |
| 5 | Noise in diffs and violation checks | `__pycache__`/pyc files trigger "protected file changed" on every loop (all OS). Aider appends `.aider*` to the tracked `.gitignore` (all OS). **Windows only:** `core.autocrlf=true` and Aider write CRLF, so whole files show as changed | Ignore `__pycache__/`, `*.pyc`, `*.pyo` in the violation check and `changed_files`; add them and `.aider*` to the clone's `.git/info/exclude`; Aider `--no-gitignore --line-endings lf`; write generated files with LF. **Windows only:** `git clone -c core.autocrlf=false`, then `git config core.autocrlf false` in the clone |
| 6 | LiteLLM proxy binds `0.0.0.0` with a committed master key | Anyone on the LAN can spend your quota (confirmed with netstat) | `--host 127.0.0.1 --port <from proxy_url>`. Never commit a real key; provider keys come from the environment |
| 7 | Free-tier token-per-minute caps | Groq free: 8,000 TPM per model, one request counts in full. A 7.5k-token file view returns 429; proxy retries 5 times and the run stalls | Check limits at kickoff. Keep Coder context small (`--map-tokens 1024`, `view_range`). **Event models will differ**: re-measure with one real request per alias, then relax the `OPENHANDS_*` limits |
| 8 | Provider stalls | A one-line request took over 120 s, then 504; Coder calls hit the timeout (6 of 16 on 04-read-only); one eval attempt hung and was killed | `coder_timeout_s = 300`, kill the process tree, count a timeout as a failed loop, mark the run `infra` in evals, keep a whole-run budget and a fallback alias |
| 9 | Fallback cannot serve the Coder | Aider requests were typically 10-15k tokens (up to about 36k); the Groq 8k-TPM fallback rejected 9.5-9.7k-token requests. Fallbacks that share one provider quota (50 requests/day on one free model) do not help either | Pick the fallback by context size and by separate quota, not by name |
| 10 | OpenHands: provider rejects a request, or the model misbehaves | `property 'prompt_cache_key' is unsupported` (400); `tool 'exec' ... not in request.tools` (400, 1 run in 5); whole large file viewed (request over the cap); `conversation.close()` hangs, orphan processes | Settings in 3.7: `capability_overrides`, exact tool names and `view_range` in the system prompt, `max_message_chars`, condenser, bounded close, kill children, `os._exit`; whole-tree kill on timeout (`killpg` on macOS) |
| 11 | Side systems decide the verdict | A locked status file, a reviewer 504 or a failed reset turns the run into `error`; after a crash `reset_hard` raises and the first error is lost | Reporter, reviewer and revision calls are best-effort and logged. On any exception reset to the last checkpoint (`except BaseException`), log if that fails, re-raise the original |
| 12 | API keys leak to children and logs | Aider or the agent can read the key from env; keys appear in event tails | Only the proxy process has real keys. Children get `child_env`: drop every `*_API_KEY`, pass only the proxy key. Redact key patterns in logged output |
| 13 | `test_cmd` uses the factory's Python, not the target's | `ModuleNotFoundError` for the target's dependencies, baseline "crashes" | Set `test_cmd` to the **target repo's** venv Python (`["<target>/.venv/bin/python", "-m", "pytest", ...]`). Run the baseline by hand first |
| 14 | Target uses `test/`, `testing/` or `spec/`, not `tests/` | Coder edits tests unnoticed; new test files in the wrong place | Protect all of those directory names (the trial missed `test/` and `testing/` at first); let the Test Writer prompt name the right directory from the analyst's context |
| 15 | **Assuming Python:** the trial factory only handles pytest | On a Go, Java, JS or C# codebase the Verifier finds no junit file, protected patterns miss `*_test.go` / `src/test`, the right-reason check rejects every test | Build the five pieces from a language profile (3.12) and run the baseline test command by hand at kickoff |

### Other traps (one-liners)

Token counting, diff truncation, the pristine-repo check, the eval table, strict settings, the pytest timeout and the `no_progress` exit code are covered in section 3.

- Wrong shell hint in the agent prompt: name the shell by platform.
- **Windows only:** `localhost` is slow (4 s on a closed port); use `127.0.0.1`. Not an issue on macOS, but `127.0.0.1` is harmless everywhere.
- A `C:/...` path in `factory.toml` breaks on macOS: use relative paths or `FACTORY_RUNS_ROOT`.
- Aider exits 0 on API or edit failure: ignore `ok`, only the Verifier decides; a no-change loop shows in `changed_files`.
- Hidden tests visible to the Coder: keep them and `.env` outside the run clone. Without Docker this only guards against accidents.

---

## 5. Saturday morning checklist (Mac)

Checked from Windows only: package names and the Python constraint against PyPI, `uv` flags against `uv 0.12.6`, and the smoke script's calls against the current code (not run against a model). **(unverified on macOS)** marks steps never run on a Mac.

**Before 9:00 (the person with the Mac; everyone else clones and reads).**

1. Install uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`, then open a new shell. (unverified on macOS)
2. `uv python install 3.12`
3. Install the tools as isolated uv tools:
   - `uv tool install "litellm[proxy]"` (PyPI package `litellm`, extra `proxy`)
   - `uv tool install --python 3.12 aider-chat` (PyPI package `aider-chat`, which needs Python below 3.13; `--python 3.12` keeps a newer system Python from breaking it). (unverified on macOS)
4. Optional: `brew install tmux` (OpenHands terminal tool). Skip Docker. (unverified on macOS)
5. Git: `git config --global user.name "<name>"` and `git config --global user.email "<email>"`. Optionally `git config --global core.autocrlf input` (git's documented value for macOS and Linux: CRLF to LF on commit, no conversion on checkout); the factory's own clones set `core.autocrlf false`.
6. In a clone of this trial repo: `uv sync`, `cp .env.example .env`, put the **rotated** keys in `.env` (`GROQ_API_KEY`, `OPENROUTER_API_KEY`), `uv run factory setup`. `factory setup` clones TinyDB from GitHub, so it needs GitHub access. `.env` is git-ignored; never paste its contents anywhere.
7. Smoke-test OpenHands on one trivial task. Start the proxy in a second terminal (`uv run factory proxy`), then run the script below. It copies the target into a throwaway run folder and runs one `OpenHandsCoder` task. **Pass:** it prints `CoderResult(ok=True, timed_out=False, ...)` and `git diff --stat` lists `tinydb/table.py`. To re-run the script, first delete `<runs_root>/oh-mac` (default `../factory-runs/oh-mac`), because `create_run` reuses the folder name. If it fails, set `coder = "aider"` and move on; do not debug OpenHands for more than 15 minutes. (unverified on macOS)

```bash
uv run python - <<'EOF'
from pathlib import Path
import subprocess
from factory.config import load_settings
from factory.coders.openhands_coder import OpenHandsCoder
from factory.events import RunLog
from factory.schemas import Plan, Task
from factory.workspace import create_run

s = load_settings(Path("factory.toml"))
rp = create_run(s.target_repo, s.runs_root, "oh-mac")
t = Task(id="t1", files=["tinydb/table.py"],
         description="Add a method Table.pluck(field) to tinydb/table.py returning a list of the field's values across all documents, skipping documents without it")
p = Plan(summary="Add Table.pluck(field)", test_plan=[], assumptions=[], tasks=[t],
         acceptance_criteria=["pluck returns the values of the field", "documents without the field are skipped"])
print(OpenHandsCoder(s, RunLog(rp.events)).run(t, p, rp.repo, None))
print(subprocess.run(["git", "diff", "--stat"], cwd=rp.repo, capture_output=True, text=True).stdout)
EOF
```

   The log tail is in the printed result and in `<runs_root>/oh-mac/events.jsonl`. `runs_root` defaults to a sibling `factory-runs` folder, so no edit is needed.
8. Confirm `claude` (Claude Code) runs on all three laptops.
9. Create the empty project, `git init`, push to a shared remote everyone can reach. Suggested branch rule: Dev 1 owns `main`; Dev 2 and 3 work on branches and merge at 12:00, 1:30 and 3:00.

**At kickoff (9:00-9:45), write down in one shared file:**

| Item | Where it goes |
|---|---|
| Endpoint base URL | `litellm.yaml` `api_base` for every alias; or one `OPENAI_API_BASE` |
| Model names (and which is biggest, fastest) | `litellm.yaml` `model:` per alias (`planner`, `reviewer`, `cheap`, `coder`, plus fallbacks) |
| API key | A local `.env` that is git-ignored. Read only by the proxy |
| Rate limits, context sizes | `OPENHANDS_*` limits and `--map-tokens` (3.7); loop, timeout and budget settings |
| Codebase language and test command | Language profile (3.12): `test_cmd` in the settings; Analyst prompt |
| Status trigger format; how requests are given | Reporter wrapper (3.9); request runner |

Then:
1. Edit `litellm.yaml`. Start the proxy: `litellm --config litellm.yaml --host 127.0.0.1 --port 4000` (keys exported in that shell, e.g. `set -a; source .env; set +a`). Keep it in its own terminal. Never leave it on `0.0.0.0`.
2. Send one real request to each alias with `curl` and time it. Note the first-token delay and any rate-limit headers.
3. Run the baseline test command by hand on the target repo and keep the exact command.
4. Start the Claude Code sessions: one prompt per dev with its part of section 3 and the interfaces agreed at 9:45.

---

## 6. Trial results

Target: TinyDB v4.9.0, Python 3.12. Coder: Aider via the proxy. Models, all free tier: Coder = OpenRouter free Nemotron 3 Ultra; the other agents = Groq free `gpt-oss-120b` (planner, test writer) and `qwen3.8-27b` (reviewer), plus `gpt-oss-20b` for the cheap summary. Event models will differ.

| Request | Verdict | Hidden tests | Loops | Wall time | Notes |
|---|---|---|---|---|---|
| 01-pluck | full_green | 7/7 | 2 | 23 min | About 210k tokens. Reviewer rejected once. Test Writer wrong-reason bug caught and repaired live |
| 02-between-query | full_green | 7/7 | 5 | 9 min | About 91k tokens. Reviewer rejected loops 1-4 |
| 03-search-limit | full_green | 8/8 | 2 | 9 min | About 78k tokens. Reviewer rejected once (asked for a test the Coder may not write) |
| 04-read-only | partial | 7/7 | 3 | 44 min | About 261k tokens. Stopped by the 40-minute run budget after the Reviewer rejected loop 2; 6 of 16 Coder calls timed out at 300 s |

Token counts undercount the Coder: some Aider calls were not parsed (the 04 row is flagged "coder tokens unavailable for some calls" in the eval file).

**Total: 29/29 hidden tests passed.** `partial` on 04 means the run budget stopped it; every hidden test already passed.

### Lessons from the evals

1. **The Reviewer, not the Coder, was the bottleneck.** Features were green by loop 1-2 in every request. The extra loops were Reviewer standards rejections (4 on 02). On 04 the 40-minute run budget stopped the run as `partial` although all hidden tests passed. The Reviewer's demands were also partly wrong: on 02, loop 2 asked to add `not_between` and loop 3 asked to remove it. **On Saturday use the strongest available model for the Reviewer, cap its rejections at 1-2 (proposed) and ship green work after that.** Drop checklist items the Coder cannot satisfy (tests).
2. **The right-reason test check worked.** It caught the Test Writer's broken tests live (a `MemoryStorage` instance where the class was needed) and the repair round fixed them.
3. **Free-model latency was high:** up to about 5 minutes per Coder call (04: 6 of 16 calls hit the 300 s timeout; calls on 02 took about 1.5 minutes). Event models should be much faster, so budget accordingly: start at 300 s, then measure a real Coder call at kickoff and adjust `coder_timeout_s` and `run_budget_s`.
4. **Free providers can hang** (504s after minutes of silence; one eval attempt stalled and was killed). Keep the coder timeout (300 s), the process-tree kill and the whole-run budget, and mark such runs `infra`.

---

## 7. Open questions for organisers

Ask at kickoff, in this order. Record each answer in the shared file.

1. **Which language and test runner does the codebase use?** Also size, test command, layout (`tests/`, `test/`, `spec/`), how to install its dependencies, whether tests run offline. Picks the language profile (3.12).
2. **Can we bring prompts, schemas and notes?** (This guide counts as notes.) If not, the team writes everything fresh and uses this only as memory.
3. **Status-trigger delivery:** what format and channel (file, HTTP, a message), how often, and what must the status contain?
4. **Models, endpoint, rate limits:** base URL, model names, context sizes, requests or tokens per minute, per team or shared, how a 429 looks.
5. **How is a feature request given?** A file, a prompt, an HTTP call? In what format? Where do unseen requests arrive?
6. **Usage meter:** is cost scored, and do Aider or OpenHands tokens count?
7. **Internet at run time:** are installs, model downloads and docs allowed while the factory runs?
8. **Hidden-test run:** working tree or commit, on which machine? Is a final commit enough?
9. **How is the finished code collected?** From a git URL (push a branch), a local path or folder, a zip, a merge into `main`? The factory leaves it in three places (README, "Where the results end up"); this decides whether `--push` is needed. Also ask whether the factory may merge its PR and run their deploy workflow (`--merge`, `--deploy`; NOTES question 7).
10. **Where do the free models come from at run time?** Endpoint, keys, quota and limits for the free or open models; this fills `litellm.yaml` (section 3.11).
