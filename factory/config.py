"""Factory settings, loaded from factory.toml."""

import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from factory.errors import FactoryError

_SECRET_HEADER = re.compile(r"auth|token|key|secret|cookie|session|password", re.IGNORECASE)
_ENV_REF = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")

class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in factory.toml must fail loudly

    runs_root: Path = Path("../factory-runs")
    target_repo: Path = Path("workspace/tinydb")
    proxy_url: str = "http://127.0.0.1:4000"
    proxy_key: str = "sk-factory-local"
    coder: Literal["openhands", "aider"] = "openhands"
    fix_loop_cap: int = 5
    stuck_after: int = 3  # end a feature when the same failure has ended this many loops (0: never)
    test_writer_repairs: int = 2
    test_revision_after_loops: int = 2
    json_retries: int = 3
    status_interval_s: int = 60  # status.json, the status POST and the Factory Floor heartbeat
    coder_timeout_s: int = 300
    coder_map_tokens: int = 1024  # Aider's repo map size; smaller keeps Coder requests under a free tier's TPM cap
    coder_typecheck: bool = True  # TypeScript repos: Aider type-checks after each edit and fixes errors in-session
    provider_wait_s: int = 60  # after a Coder stopped on a rate limit or too-large request: wait before the next loop
    provider_error_cap: int = 3  # this many Coder provider errors in a row end the feature's loop
    test_timeout_s: int = 600  # one test run (baseline, verify, scoring)
    install_timeout_s: int = 900  # one dependency install command
    run_budget_s: int = 10800  # wall-clock budget for a whole run
    # clock time at which a run winds up (report, branch, PR), whenever it started: "HH:MM" (today) or
    # "YYYY-MM-DD HH:MM", local time; "" = off. The earlier of this and run_budget_s wins.
    stop_at: str = ""
    feature_budget_s: int = 2400  # wall-clock budget for one feature; checked between coder tasks and loops
    stack: str = "auto"  # a profile name from factory.stacks, or "auto" to detect
    test_cmd: list[str] = []  # empty = use the stack profile's command
    lint_cmd: list[str] = []
    checklist: Path = Path("checklists/standards.md")
    question_timeout_s: int = 120
    ask_questions: bool = True
    status_export_path: Path | None = None
    team_name: str = "ai-factory"
    reviewer_max_rejections: int = 2  # at 1 the review points never reached the Coder (runs of 11 Dec)
    reviewer_cited_only: bool = True
    destructive_guard: bool = True  # block destructive operations in code the agents add, before anything runs it
    guard_env: bool = True  # drop database URLs and cloud credentials from the factory's environment at run start
    guard_env_keep: list[str] = []  # variable names guard_env keeps, e.g. ["DATABASE_URL"] for a local test database
    max_features: int = 8
    retry_failed_features: bool = True
    push: bool = False
    build_check: bool = True  # build the finished code once at the end of a run (never changes the verdict)
    build_timeout_s: int = 600
    build_in_loop: bool = True  # also build every green loop of a feature; a failing build is reverted with its output
    pr: bool = True  # with push: open (or update) a pull request for the delivery branch
    # "branch": push factory/<run id> (and the PR flow above). "main": also fast-forward the target branch (pr_base,
    # else main) to the run's last green commit, no PR and no squash merge, so every commit on it is the factory's
    push_target: Literal["branch", "main"] = "branch"
    git_name: str = "factory"  # author and committer of every commit the factory makes
    git_email: str = "factory@localhost"
    # services the tests need, started before the baseline (factory/services.py)
    services: bool = True  # docker compose up -d --wait and the database scripts
    services_timeout_s: int = 600
    db_setup_cmds: list[list[str]] = []  # empty = the repo's db:reset / db:setup, else db:migrate + db:seed
    # the finished app in a real browser, at the end of a run (factory/browser.py); reports, never blocks
    browser_check: bool = True
    app_start_cmd: list[str] = []  # empty = the repo's dev script, else each workspace package's dev, else start
    app_url: str = "http://localhost:5173"  # the page to open once the app is up (Vite's default port)
    app_start_timeout_s: int = 120
    browser_timeout_s: int = 300
    browser_max_pages: int = 5  # the home page plus the app's own links, clicked one by one
    # the run's trail committed into the repo: factory-logs/<run id>/, FACTORY.md, README section (factory/trail.py)
    trail: bool = True
    # new GitHub issues of the repo become change requests (factory/issues.py)
    issues: bool = True
    issues_watch_s: int = 0  # after the last feature, keep looking for new issues this long (0: do not wait)
    pr_review: bool = True  # post the factory's review as a comment on the pull request
    merge: bool = False  # squash-merge the pull request when every gate and the repo's checks pass (needs push)
    deploy: bool = False  # run the repo's deploy workflow after the merge (needs merge)
    deploy_workflow: str = ""  # workflow file name (deploy.yml) or name; empty = find one with "deploy" in it
    checks_timeout_s: int = 900
    deploy_timeout_s: int = 900
    pr_base: str = ""  # base branch of the pull request; empty = the run's --ref branch, else the default branch
    workspace_root: Path = Path("workspace")
    rules_dir: Path = Path("rules")
    standards_check: bool = True  # scan each green candidate for Coditas standards (Potato login, Sunset UI)
    prices_per_mtok: dict[str, float] = {}  # model alias -> USD per 1M tokens
    # change requests that modify tested behaviour (factory/supersede.py)
    supersede_tests: bool = True  # classify each change request; retire the tests of behaviour it replaces
    supersede_initial: bool = True  # the same for the problem statement against the repo's own tests
    supersede_max_tests: int = 10  # most tests one change may retire; the rest are logged, not retired
    supersede_initial_max_tests: int = 3  # the same cap for the problem statement (the repo's own tests)
    supersede_in_loop: bool = True  # once per feature: retire old tests that only the change breaks (by their code)
    # status POSTed to the organisers' URL (factory/status_push.py)
    status_url: str = ""  # empty = off
    status_headers: dict[str, str] = {}  # header -> value; "${ENV_NAME}" is read from the environment
    status_fields: dict[str, str] = {}  # payload key -> status field ("a.b"), "=literal" or "{a} of {b}"; {} = default
    status_timeout_s: float = 5.0
    status_retries: int = 2
    status_queue_max: int = 500  # unsent payloads kept in status-outbox.jsonl
    # Factory Floor, the organisers' screen (factory/floor.py): stages at the start, heartbeats, done at the end
    floor_url: str = ""  # e.g. "http://SERVER:8787/v1/events"; empty = off
    floor_token_env: str = "FLOOR_TOKEN"  # the environment variable holding the team token (never put it here)
    # security gate before each green commit (factory/security.py)
    security_check: bool = True
    security_semgrep: bool = True
    # registry rulesets (need network) or local rules files/folders, comma-separated
    security_semgrep_config: str = "p/default,p/owasp-top-ten"
    security_dep_audit: bool = True  # pip-audit / npm audit for dependencies the diff adds
    security_block_severity: Literal["low", "medium", "high", "critical"] = "high"
    security_timeout_s: int = 300
    # failed CI checks / deploy become a GitHub issue and a change request (factory/tickets.py)
    tickets: bool = True
    tickets_max: int = 3  # auto-tickets per run
    tickets_wait_checks: bool = False  # without merge, still wait for the PR's checks so a failure is ticketed
    # pull request description (factory/ledger.py)
    pr_summary: bool = True  # one `cheap` call for a "What changed and why" paragraph; false = the fixed text

    @field_validator("stop_at")
    @classmethod
    def _stop_at_format(cls, value: str) -> str:
        return _check_stop_at(value)

    @field_validator("status_headers")
    @classmethod
    def _no_literal_secrets(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if _SECRET_HEADER.search(name) and not _ENV_REF.search(value):
                raise ValueError(f'status_headers["{name}"] must read its secret from the environment, '
                                 f'e.g. "Bearer ${{STATUS_TOKEN}}"; never put the token itself in factory.toml')
        return headers


_PATH_FIELDS = ("runs_root", "target_repo", "checklist", "workspace_root", "rules_dir", "status_export_path")
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:[\\/]")


_STOP_AT = re.compile(r"^(\d{4}-\d{2}-\d{2} )?([01]\d|2[0-3]):[0-5]\d$")


def _check_stop_at(value: str) -> str:
    value = value.strip()
    if value and not _STOP_AT.match(value):
        raise ValueError('stop_at must be "HH:MM" or "YYYY-MM-DD HH:MM" (24-hour, local time), or ""')
    if value and len(value) > 5:
        from datetime import datetime
        datetime.strptime(value, "%Y-%m-%d %H:%M")  # a real date
    return value


def seconds_until_stop(stop_at: str, now=None) -> float | None:
    """Seconds from `now` (local) to `stop_at`; None when it is unset. Negative once the time has passed."""
    from datetime import datetime

    if not stop_at:
        return None
    now = now or datetime.now()
    if len(stop_at) == 5:
        hour, minute = map(int, stop_at.split(":"))
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    else:
        target = datetime.strptime(stop_at, "%Y-%m-%d %H:%M")
    return (target - now).total_seconds()



def _on_windows() -> bool:
    return sys.platform == "win32"


def load_settings(path: Path = Path("factory.toml")) -> Settings:
    """Load settings; relative paths resolve against the toml's folder."""
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    settings = Settings(**data)
    runs_override = os.environ.get("FACTORY_RUNS_ROOT")
    if runs_override:
        settings.runs_root = Path(runs_override)
    base = path.resolve().parent
    for name in _PATH_FIELDS:
        value = getattr(settings, name)
        if value is None:
            continue
        if not _on_windows() and _DRIVE_LETTER.match(str(value)):
            raise FactoryError(
                f"{name} = {str(value)!r} is a Windows drive-letter path but this host is not Windows; "
                "use a relative path in factory.toml (relative to its folder) or set FACTORY_RUNS_ROOT"
            )
        if not value.is_absolute():
            setattr(settings, name, base / value)
    return settings
