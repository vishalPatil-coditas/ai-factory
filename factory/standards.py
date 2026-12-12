"""House standards scan: Potato for login, Sunset UI for web UI, checked on the added lines of a diff.

Modelled on `factory.secrets`: deterministic regexes, conservative on purpose (a false positive costs
a fix loop). The rules themselves live in the rules folder. The Sunset UI checks run only for a repo
whose package.json lists a `sunset-ui` package (any scope); the name found is used for the imports.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from factory.secrets import _HUNK, _post_image_path
from factory.workspace import diff_text

POTATO_DOC = "the Potato rules in the rules folder"
SUNSET_DOC = "the Sunset UI rules in the rules folder"

_SKIP_DIRS = frozenset({
    "node_modules", "dist", "build", "out", "coverage", ".next", ".nuxt", ".svelte-kit", ".venv", "venv",
    "__pycache__", "target", "vendor", ".git",
})
_SOURCE_SUFFIXES = frozenset({
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".py", ".java", ".kt", ".go", ".cs", ".rb", ".vue",
    ".svelte", ".html", ".css", ".scss",
})
_JSX_SUFFIXES = frozenset({".jsx", ".tsx"})
_UI_SUFFIXES = _JSX_SUFFIXES | {".js", ".ts", ".mjs", ".vue", ".svelte", ".html", ".css", ".scss"}
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__|spec|e2e)/|\.(?:test|spec)\.|(?:^|/)test_[^/]*$|_test\.[a-z]+$")


@dataclass(frozen=True)
class StandardsHit:
    path: str
    line: int  # line number in the post-image file
    rule: str
    message: str


def _is_source(path: str) -> bool:
    pure = PurePosixPath(path)
    if any(part in _SKIP_DIRS for part in pure.parts[:-1]):
        return False
    name = pure.name
    return (pure.suffix in _SOURCE_SUFFIXES or name in ("package.json", "pyproject.toml")
            or (name.startswith("requirements") and pure.suffix == ".txt"))


def _is_test(path: str) -> bool:
    return bool(_TEST_PATH.search(path))


# --- Potato -------------------------------------------------------------------------------

_AUTH_SDK = re.compile(
    r"""["']next-auth/providers/(?:google|github|credentials|azure-ad|auth0|okta|cognito)["'/]"""
    r"""|["']passport-(?:local|google-oauth[\w-]*)["']"""
    r"""|["'](?:firebase|@firebase|firebase-admin)/auth["'/]"""
    r"""|["']@auth0/"""
    r"""|["']@clerk/"""
    r"""|["']@supabase/auth"""
    r"""|["'](?:aws-amplify/auth|@aws-amplify/auth|amazon-cognito-identity-js)["'/]"""
    r"""|^\s*(?:from|import)\s+allauth\b"""
    r"""|["']allauth(?:\.[\w.]+)?["']"""
    r"""|^\s*django-allauth\b""",
)
_PASSWORD_HASH = re.compile(
    r"""["'](?:bcrypt|bcryptjs|bcrypt-ts|argon2|@node-rs/bcrypt|@node-rs/argon2)["']"""
    r"""|["'/]golang\.org/x/crypto/(?:bcrypt|argon2)["']"""
    r"""|^\s*(?:import|from)\s+(?:bcrypt|argon2|passlib)\b"""
    r"""|\b(?:generate|check)_password_hash\b"""
    r"""|\b(?:BCrypt|Argon2|Pbkdf2)PasswordEncoder\b"""
    r"""|^\s*(?:bcrypt|argon2-cffi|argon2|passlib)\s*(?:[=<>~!]|$)""",
    re.MULTILINE,
)
_FLASK_LOGIN = re.compile(r"""^\s*(?:from|import)\s+flask_login\b|["']flask-login["']|^\s*flask-login\b""")
_LOCAL_PASSWORD_CHECK = re.compile(r"\bcheck_password_hash\b|\bbcrypt\b")
_CLIENT_SECRET = re.compile(
    r"""client[_-]?secret\w*["']?\s*[:=]\s*["'][^"'\s]{4,}["']""", re.IGNORECASE
)
_ENV_READS = ("os.environ", "process.env", "getenv", "${", "import.meta.env", "config(", "settings.")

_AUTH_MSG = (f"a self-contained auth provider/SDK is not allowed; log in through Potato "
             f"(Authorization Code + PKCE, see {POTATO_DOC})")
_PASSWORD_MSG = (f"own password login/hashing is not allowed; use Potato for login, no local passwords "
                 f"(see {POTATO_DOC})")
_SECRET_MSG = (f"client secret must come from environment variables (POTATO_CLIENT_SECRET), never a "
               f"string literal (see {POTATO_DOC})")


def _potato(path: str, line: str, flask_login_ok: bool) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if _AUTH_SDK.search(line):
        found.append(("potato-auth-sdk", _AUTH_MSG))
    elif not flask_login_ok and _FLASK_LOGIN.search(line):
        found.append(("potato-auth-sdk", _AUTH_MSG + "; Flask-Login with local passwords is not allowed"))
    if _PASSWORD_HASH.search(line):
        found.append(("potato-password-login", _PASSWORD_MSG))
    if (not _is_test(path) and _CLIENT_SECRET.search(line)
            and not any(marker in line for marker in _ENV_READS)):
        found.append(("potato-client-secret", _SECRET_MSG))
    return found


# --- Sunset UI ----------------------------------------------------------------------------

_FOREIGN_UI = re.compile(
    r"""["'](?:@mui/|@chakra-ui/|@mantine/|@nextui-org/|@heroui/|@headlessui/|@radix-ui/|@fluentui/"""
    r"""|@fortawesome/"""
    r"""|(?:antd|react-bootstrap|primereact|semantic-ui-react|react-icons|lucide-react)(?=["'/]))"""
)
_TOKEN_OVERRIDE = re.compile(
    r"""--(?:sunset|sn)-[\w-]+["']?\s*:|setProperty\(\s*["']--(?:sunset|sn)-"""
)
_COLOUR = re.compile(r"""(?<![\w&/#])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![\w-])|\brgba?\(""")
_STRING = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`""")
_LINK_ATTR = re.compile(r"""\b(?:href|to|id|name|htmlFor|for)\s*=\s*["{]*\s*["'`]#|url\(\s*["']?#""")
_RESTYLE_ATTR = re.compile(r"(?<![\w-])(?:className|style|classNames|wrapperStyle)\s*=")
_RESTYLE_MSG = (f"do not restyle a Sunset component (className/style are dropped); wrap it in your own "
                f"element for spacing and layout (see {SUNSET_DOC})")
_FOREIGN_MSG = (f"use Sunset UI components (the Sunset UI package) and no other UI kit or icon set "
                f"(see {SUNSET_DOC})")
_COLOUR_MSG = (f"no hard-coded colours; read a Sunset token such as var(--sunset-status-success) "
               f"(see {SUNSET_DOC})")
_TOKEN_MSG = f"never set --sunset-* or --sn-* variables; use Sunset's tokens as they are (see {SUNSET_DOC})"
_COMPONENTS_UI_MSG = (f"do not create your own components/ui; import the component from "
                      f"the Sunset UI package (see {SUNSET_DOC})")
# the Sunset checks apply only to a repo that uses Sunset UI (the Sunset UI rules say the same): a plain
# React repo is not pushed onto a private package registry it cannot install from (run 20261211-222201).
# The npm package name (scoped or not) is read from the repo's own package.json.
_SUNSET_DEP = re.compile(r'"((?:@[\w.-]+/)?sunset-ui)"\s*:')


def _sunset_import(package: str) -> re.Pattern[str]:
    return re.compile(
        rf"""import\s+(?:(\w+)\s*,?\s*)?(?:\{{([^}}]*)\}})?\s*from\s*["']{re.escape(package)}(?:/[^"']*)?["']"""
    )


def find_sunset_package(repo: Path) -> str | None:
    """The Sunset UI package name (`sunset-ui` or `@scope/sunset-ui`) a package.json of the repo (outside
    node_modules and build output) lists as a dependency; None when there is none."""
    for folder, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if "package.json" not in files:
            continue
        try:
            text = (Path(folder) / "package.json").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = _SUNSET_DEP.search(text)
        if found:
            return found.group(1)
    return None


def is_web_ui_repo(repo: Path) -> bool:
    """True when a package.json (outside node_modules and build output) lists Sunset UI."""
    return find_sunset_package(repo) is not None


def _sunset_tags(text: str, package: str) -> set[str]:
    """Local names of components imported from the Sunset UI `package` (named, aliased or default)."""
    tags: set[str] = set()
    for default, names in _sunset_import(package).findall(text):
        if default:
            tags.add(default)
        for part in (names or "").split(","):
            part = re.sub(r"^\s*type\s+", "", part.strip())
            if part:
                tags.add(part.split(" as ")[-1].strip())
    return {t for t in tags if t[:1].isupper()}


def _top_level_attrs(text: str, start: int) -> tuple[str, int]:
    """The attribute text of the JSX tag opened before `start`, with everything nested (braces and
    quoted values) blanked out, and the index just after the tag. Newlines are kept for line counting."""
    out: list[str] = []
    depth, quote, i = 0, "", start
    limit = min(len(text), start + 4000)
    while i < limit:
        c = text[i]
        if quote:
            if c == "\\":
                out.append(" ")
                i += 1
            elif c == quote:
                quote = ""
            out.append("\n" if c == "\n" else " ")
        elif c in "\"'`":
            quote = c
            out.append(" ")
        elif c == "{":
            depth += 1
            out.append(" ")
        elif c == "}":
            depth = max(0, depth - 1)
            out.append(" ")
        elif depth:
            out.append("\n" if c == "\n" else " ")
        elif c == ">":
            return "".join(out), i + 1
        else:
            out.append(c)
        i += 1
    return "".join(out), i


def _restyled_lines(text: str, tags: set[str]) -> list[int]:
    """1-based lines of className/style attributes on JSX elements whose tag is a Sunset import."""
    if not tags:
        return []
    names = "|".join(re.escape(t) for t in sorted(tags))
    opener = re.compile(rf"<(?:{names})(?![\w$.-])")
    lines: list[int] = []
    for m in opener.finditer(text):
        attrs, _ = _top_level_attrs(text, m.end())
        for a in _RESTYLE_ATTR.finditer(attrs):
            lines.append(text.count("\n", 0, m.end() + a.start()) + 1)
    return lines


def _colour_in_string(line: str) -> bool:
    stripped = line.lstrip()
    if stripped.startswith(("//", "*", "/*")) or _LINK_ATTR.search(line):
        return False
    return any(_COLOUR.search(s) for s in _STRING.findall(line))


# --- diff ---------------------------------------------------------------------------------


def _parse_added(diff: str) -> tuple[dict[str, list[tuple[int, str]]], set[str]]:
    """({post-image path: [(line, text) of added lines]}, paths of new files)."""
    added: dict[str, list[tuple[int, str]]] = {}
    new_files: set[str] = set()
    path: str | None = None
    is_new = in_hunk = False
    line_no = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk, is_new = None, False, False
            continue
        if not in_hunk:
            if raw.startswith("--- ") and raw[4:].strip() == "/dev/null":
                is_new = True
            elif raw.startswith("+++ "):
                path = _post_image_path(raw)
                if path is not None:
                    added.setdefault(path, [])
                    if is_new:
                        new_files.add(path)
            else:
                match = _HUNK.match(raw)
                if match:
                    in_hunk, line_no = True, int(match.group(1))
            continue
        match = _HUNK.match(raw)
        if match:
            line_no = int(match.group(1))
        elif raw.startswith("+"):
            if path is not None:
                added[path].append((line_no, raw[1:]))
            line_no += 1
        elif raw.startswith(" "):
            line_no += 1
    return added, new_files


def scan(repo: Path, base_sha: str) -> list[StandardsHit]:
    """Standards violations on the lines added between base_sha and the working tree."""
    added, new_files = _parse_added(diff_text(repo, base_sha))
    added = {p: lines for p, lines in added.items() if _is_source(p) or p in new_files}
    sunset_package = find_sunset_package(repo)
    web_ui = sunset_package is not None
    # Flask-Login is only a problem next to local password checks added in the same change.
    flask_login_ok = not any(_LOCAL_PASSWORD_CHECK.search(t) for lines in added.values() for _, t in lines)
    hits: dict[tuple[str, int, str], StandardsHit] = {}

    def add(path: str, line: int, rule: str, message: str) -> None:
        hits.setdefault((path, line, rule), StandardsHit(path, line, rule, message))

    for path in sorted(added):
        suffix = PurePosixPath(path).suffix
        if web_ui and path in new_files and re.search(r"(?:^|/)components/ui/", path) \
                and not any(part in _SKIP_DIRS for part in PurePosixPath(path).parts):
            add(path, 1, "sunset-components-ui", _COMPONENTS_UI_MSG)
        if not _is_source(path):
            continue
        for line_no, text in added[path]:
            for rule, message in _potato(path, text, flask_login_ok):
                add(path, line_no, rule, message)
            if not web_ui:
                continue
            if _FOREIGN_UI.search(text):
                add(path, line_no, "sunset-foreign-ui", _FOREIGN_MSG)
            if _TOKEN_OVERRIDE.search(text):
                add(path, line_no, "sunset-token-override", _TOKEN_MSG)
            if suffix in _JSX_SUFFIXES and not _is_test(path) and _colour_in_string(text):
                add(path, line_no, "sunset-raw-colour", _COLOUR_MSG)
        if web_ui and suffix in _JSX_SUFFIXES and added[path]:
            try:
                content = (repo / path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            added_lines = {n for n, _ in added[path]}
            for line_no in _restyled_lines(content, _sunset_tags(content, sunset_package or "")):
                if line_no in added_lines:
                    add(path, line_no, "sunset-restyle", _RESTYLE_MSG)
    return sorted(hits.values(), key=lambda h: (h.path, h.line, h.rule))


def format_hits(hits: list[StandardsHit]) -> str:
    """One `path:line [rule] message` line per hit."""
    return "\n".join(f"{h.path}:{h.line} [{h.rule}] {h.message}" for h in hits)
