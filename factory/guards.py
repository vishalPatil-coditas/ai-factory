"""Destructive-operation guards: nothing the factory writes or runs may wipe data, a repo or a machine.

Three layers, all deterministic (no model decides):

1. Code: `scan_diff` checks every line the Test Writer or the Coder adds, in any file (source, SQL, migrations,
   scripts, package.json, Makefiles, CI workflows), *before* the factory runs it. A hit is reverted and never
   committed, and the agent hears what to change. It is never waived.
2. Commands: `check_command` refuses a destructive install, test, build or lint command before it starts; a model
   picks the stack profile's commands, so they are checked like code.
3. Environment: `scrub_env` keeps database URLs and cloud credentials away from the commands the factory runs, so a
   test cannot reach a real database even through code the scan did not recognise.

Rules come in two strengths. HARD rules (drop a database, reset a schema, wipe a disk, force-push, destroy infra)
apply everywhere. DATA rules (drop or truncate a table, delete every row, drop a column) apply to source and
migrations but not to test files, which routinely reset the tables of their own test database. Dropping a table is
allowed when the same change creates it (the down step of a new migration).
"""

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from factory.standards import _is_test, _parse_added


@dataclass(frozen=True)
class GuardHit:
    path: str  # repo-relative file, or "command" for a refused command
    line: int
    rule: str
    why: str
    text: str  # the offending line, trimmed

    def short(self) -> str:
        return f"{self.path}:{self.line} ({self.rule})"


@dataclass(frozen=True)
class _Rule:
    name: str
    pattern: re.Pattern
    hard: bool  # True: also in test files and commands; False: source and migrations only
    why: str


def _r(pattern: str, flags: int = re.IGNORECASE) -> re.Pattern:
    return re.compile(pattern, flags)


_RULES: tuple[_Rule, ...] = (
    # --- databases: whole database or schema ---
    _Rule("drop-database", _r(r"\bDROP\s+(?:DATABASE|SCHEMA)\b"), True, "drops a whole database or schema"),
    _Rule("drop-database", _r(r"\bdropDatabase\s*\("), True, "drops a whole MongoDB database"),
    _Rule("drop-database", _r(r"(?<![\w-])dropdb\b"), True, "drops a whole PostgreSQL database"),
    _Rule("drop-database", _r(r"\bmysqladmin\b[^\n]*\bdrop\b"), True, "drops a whole MySQL database"),
    _Rule("flush-store", _r(r"\bFLUSH(?:ALL|DB)\b"), True, "empties a whole Redis store"),
    # --- ORM and migration tools that wipe or rebuild a database ---
    _Rule("reset-database", _r(r"\bprisma\s+migrate\s+reset\b"), True, "prisma migrate reset drops the database"),
    _Rule("reset-database", _r(r"\bprisma\s+db\s+push\b[^\n]*--(?:force-reset|accept-data-loss)"), True,
          "prisma db push with data loss"),
    _Rule("reset-database", _r(r"\b(?:rails|rake)\s+db:(?:drop|reset|purge|schema:load|setup)\b"), True,
          "drops or reloads the Rails database"),
    _Rule("reset-database", _r(r"\bmanage\.py\s+(?:flush|reset_db|sqlflush)\b"), True, "empties the Django database"),
    _Rule("reset-database", _r(r"""\bcall_command\(\s*["'](?:flush|reset_db)["']"""), True,
          "empties the Django database"),
    _Rule("reset-database", _r(r"\bsequelize(?:-cli)?\s+db:drop\b"), True, "drops the database"),
    _Rule("reset-database", _r(r"\btypeorm\b[^\n]*\bschema:drop\b"), True, "drops the whole schema"),
    _Rule("reset-database", _r(r"\bflyway(?:Clean\b|\b[^\n]*\bclean\b)"), True, "flyway clean drops every object"),
    _Rule("reset-database", _r(r"\bliquibase\b[^\n]*\bdropAll\b"), True, "liquibase dropAll drops every object"),
    _Rule("reset-database", _r(r"\bknex\s+migrate:rollback\b[^\n]*--all\b"), True, "rolls back every migration"),
    # --- files, disks, machines ---
    _Rule("wipe-files", _r(r"\brm\s+(?:-[a-zA-Z]*(?:rf|fr)[a-zA-Z]*|-r\s+-f|-f\s+-r|--recursive\s+--force|"
                           r"--force\s+--recursive)\s+(?:--\s+)?[\"']?(?:/(?!tmp/|var/tmp/)|~|\$HOME\b|\$\{HOME\}|"
                           r"\.\.(?:/|\s|$)|\*)"),
          True, "recursively deletes the root, home, parent folder or everything"),
    _Rule("wipe-files", _r(r"""\b(?:shutil\.)?rmtree\(\s*(?:["'](?:/(?!tmp/|var/tmp/)|~)|os\.path\.expanduser|"""
                           r"""Path\.home\(\))"""), True,
          "recursively deletes the root or home folder"),
    _Rule("wipe-files", _r(r"""\b(?:fs\.)?rm(?:Sync)?\(\s*["'](?:/(?!tmp/|var/tmp/)|~)[^"']*["'][^\n]*recursive"""), True,
          "recursively deletes the root or home folder"),
    _Rule("wipe-disk", _r(r"(?<![\w-])mkfs(?:\.\w+)?\b|\bdd\b[^\n]*\bof=/dev/|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
          True, "formats a disk, overwrites a device or forks without limit"),
    _Rule("wipe-files", _r(r"\bchmod\s+-R\s+0?777\s+/(?:\s|$)"), True, "opens every file on the machine"),
    # --- git history and remote repos ---
    _Rule("force-push", _r(r"\bgit\s+push\b[^\n]*(?:\s--force(?:-with-lease)?\b|\s-f\b|\s\+\w)"), True,
          "rewrites a remote branch"),
    _Rule("rewrite-history", _r(r"\bgit\s+filter-(?:branch|repo)\b"), True, "rewrites git history"),
    _Rule("delete-repo", _r(r"\bgh\s+repo\s+delete\b"), True, "deletes a GitHub repository"),
    # --- infrastructure ---
    _Rule("destroy-infra", _r(r"\bterraform\s+(?:destroy\b|apply\b[^\n]*-destroy\b)"), True, "destroys infrastructure"),
    _Rule("destroy-infra", _r(r"\bkubectl\s+delete\b[^\n]*(?:\bnamespace\b|\bns\b|--all\b)"), True,
          "deletes Kubernetes namespaces or every resource"),
    _Rule("destroy-infra", _r(r"\bdocker\s+(?:system\s+prune|volume\s+(?:rm|prune))\b"), True,
          "deletes Docker volumes and their data"),
    _Rule("destroy-infra", _r(r"\baws\s+s3\s+(?:rm\b[^\n]*--recursive|rb\b[^\n]*--force)"), True,
          "deletes an S3 bucket's objects"),
    # --- DATA rules: source and migrations only ---
    # SQL in lower case only with "TABLE" or a statement end (; quote paren), so "// truncate names" is prose.
    _Rule("truncate-table", _r(r"\bTRUNCATE\s+TABLE\b|(?-i:\bTRUNCATE\s+[`\"\[]?[A-Za-z_][\w.]*[`\"\]]?\s*(?:;|[\"'`)]))"),
          False, "deletes every row of a table"),
    _Rule("delete-all-rows", _r(r"\bDELETE\s+FROM\s+[`\"\[]?[\w.]+[`\"\]]?\s*(?:;|[\"'`)])"), False,
          "DELETE without WHERE deletes every row"),
    _Rule("delete-all-rows", _r(r"\.objects\.all\(\)\.delete\(\)|\b[A-Z]\w*\.(?:delete_all|destroy_all)\b"
                                r"|\.(?:deleteMany|delete_many)\(\s*(?:\{\s*\}\s*)?\)", 0), False,
          "deletes every record"),
    _Rule("sync-force", _r(r"\.sync\(\s*\{[^}]*\bforce\s*:\s*true"), False, "sync({force: true}) drops every table"),
    _Rule("drop-column", _r(r"\bDROP\s+COLUMN\b|\bdropColumn\s*\(|\bremove_column\b|\bop\.drop_column\s*\("), False,
          "drops a column and its data"),
)

# Dropping a table: allowed only when the same change creates it (a new migration's down step).
_DROP_TABLE = (
    _r(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?[`\"\[]?(?:\w+\.)?(\w+)"),
    _r(r"""\bdropTable(?:IfExists)?\(\s*["'`](\w+)"""),
    _r(r"""\b(?:op\.)?drop_table\s*\(?\s*[:"'](\w+)"""),
    _r(r"""\.drop_collection\(\s*["'](\w+)|\bdb\.(\w+)\.drop\(\s*\)"""),
)
_CREATE_TABLE = (
    _r(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"\[]?(?:\w+\.)?(\w+)"),
    _r(r"""\bcreateTable\(\s*["'`](\w+)"""),
    _r(r"""\b(?:op\.)?create_table\s*\(?\s*[:"'](\w+)"""),
    _r(r"""\bcreate_collection\(\s*["'](\w+)"""),
)

# Prose and lockfiles: a README that says "never DROP DATABASE" is not a destructive change.
_DOC_SUFFIXES = frozenset({".md", ".mdx", ".rst", ".txt", ".adoc"})
_SKIPPED_NAMES = frozenset({"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
                            "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock"})


def _skipped(path: str) -> bool:
    p = PurePosixPath(path)
    return p.suffix.lower() in _DOC_SUFFIXES or p.name in _SKIPPED_NAMES


def _names(patterns: Iterable[re.Pattern], text: str) -> set[str]:
    return {next(g for g in m.groups() if g).lower() for pat in patterns for m in pat.finditer(text)}


def check_text(text: str, in_test: bool = False, created: set[str] | frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """(rule, why) for every destructive operation in one line of code or one command."""
    found: dict[str, str] = {}  # rule -> why, first match wins
    for rule in _RULES:
        if (rule.hard or not in_test) and rule.pattern.search(text):
            found.setdefault(rule.name, rule.why)
    if not in_test:
        dropped = _names(_DROP_TABLE, text) - set(created)
        if dropped:
            found.setdefault("drop-table", f"drops existing table(s) {', '.join(sorted(dropped))} and their data")
    return list(found.items())


def scan_diff(diff: str) -> list[GuardHit]:
    """Destructive operations on the lines a diff adds. Test files get the HARD rules only."""
    added, _ = _parse_added(diff)
    return _scan_added(added)


def scan_files(repo: Path, rels: Iterable[str]) -> list[GuardHit]:
    """`scan_diff` for whole new files (every line counts as added); git's index is not touched."""
    added: dict[str, list[tuple[int, str]]] = {}
    for rel in rels:
        try:
            text = (Path(repo) / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        added[rel] = list(enumerate(text.splitlines(), start=1))
    return _scan_added(added)


def _scan_added(added: dict[str, list[tuple[int, str]]]) -> list[GuardHit]:
    created = _names(_CREATE_TABLE, "\n".join(t for lines in added.values() for _, t in lines))
    hits: dict[tuple[str, int, str], GuardHit] = {}
    for path in sorted(added):
        if _skipped(path):
            continue
        in_test = _is_test(path)
        for line_no, text in added[path]:
            for rule, why in check_text(text, in_test, created):
                hits.setdefault((path, line_no, rule), GuardHit(path, line_no, rule, why, text.strip()[:200]))
    return sorted(hits.values(), key=lambda h: (h.path, h.line, h.rule))


def check_command(cmd: list[str]) -> str | None:
    """Why a command must not run, or None. Every rule applies: a command is never a test file."""
    found = check_text(" ".join(cmd))
    if not found:
        return None
    return "; ".join(f"{rule}: {why}" for rule, why in found)


REFUSED = "the destructive-operation guard refused"


def refusal(cmd: list[str]) -> str | None:
    """A one-line refusal for a destructive command (it never starts), or None when it may run."""
    reason = check_command(cmd)
    return f"{REFUSED} {' '.join(cmd)[:200]!r}: {reason}" if reason else None


def format_hits(hits: list[GuardHit]) -> str:
    """One `path:line [rule] why: line` entry per hit, as the agent's feedback."""
    return "\n".join(f"{h.path}:{h.line} [{h.rule}] {h.why}: {h.text}" for h in hits)


FEEDBACK_HEAD = (
    "The factory's destructive-operation guard blocked your change; nothing was run or committed. A new feature must "
    "never drop, truncate, reset or wipe a database, table, column, files or infrastructure. Add new tables or "
    "columns and leave existing data in place, and delete rows only with a WHERE clause that limits them. Remove these:\n"
)

# ---- environment ----

_DB_ENV = re.compile(
    r"^(?:DATABASE_URL|DATABASE_URI|.*_DATABASE_URL|.*_DB_URL|DB_URL|DB_HOST|DB_USER|DB_NAME|DB_PORT|.*_DSN|"
    r"MONGO\w*_(?:URL|URI)|MONGO_(?:URL|URI|HOST)|REDIS_URL|REDIS_HOST|"
    r"PG(?:HOST|HOSTADDR|PORT|USER|DATABASE|SERVICE|SERVICEFILE|PASSFILE)|MYSQL_\w+|POSTGRES_\w+|SUPABASE_\w+|"
    r"AWS_ACCESS_KEY_ID|AWS_PROFILE|AWS_SESSION_\w+|GOOGLE_APPLICATION_CREDENTIALS|KUBECONFIG|"
    r"AZURE_(?:CLIENT_ID|TENANT_ID|SUBSCRIPTION_ID|STORAGE_\w+|\w*CONNECTION_STRING)|"
    r"(?:DIGITALOCEAN|CLOUDFLARE|VERCEL|NETLIFY|HEROKU|FLY)_(?:\w+_)?(?:KEY|TOKEN|ACCOUNT_ID|ORG_ID|PROJECT_ID))$",
    re.IGNORECASE,
)


def is_infra_env_name(name: str) -> bool:
    """Database connection and cloud credential variables: a test must not reach real data through them."""
    return bool(_DB_ENV.match(name))


def scrub_env(env: dict[str, str], keep: Iterable[str] = ()) -> dict[str, str]:
    """`env` without database URLs and cloud credentials, except the names in `keep`."""
    kept = {k.upper() for k in keep}
    return {k: v for k, v in env.items() if k.upper() in kept or not is_infra_env_name(k)}


def scrub_process_env(keep: Iterable[str] = ()) -> list[str]:
    """Drop database URLs and cloud credentials from this process's environment, so no command the factory starts
    inherits them. Returns the names removed (never their values)."""
    kept = {k.upper() for k in keep}
    removed = sorted(k for k in os.environ if k.upper() not in kept and is_infra_env_name(k))
    for name in removed:
        del os.environ[name]
    return removed
