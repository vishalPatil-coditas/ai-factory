"""Repo intake (URL or local path) and delivery of the finished work as a branch."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from factory.errors import FactoryError
from factory.workspace import _git

_SCHEME_URL = re.compile(r"^(https?|ssh|file)://", re.IGNORECASE)
_SCP_URL = re.compile(r"^[\w.-]+@[\w.-]+:")
_ANY_SCHEME = re.compile(r"^[\w.+-]+://")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")
_USERINFO = re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]*://)([^/\s]*)@")


@dataclass
class Pristine:
    path: Path  # local pristine clone or the given local repo
    url: str | None  # original URL when given one (push target)


def is_url(source: str) -> bool:
    return bool(_SCHEME_URL.match(source) or _SCP_URL.match(source))


def repo_slug(source: str) -> str:
    """'github.com/acme/shop.git' -> 'acme-shop'; safe to use as a directory name."""
    if _ANY_SCHEME.match(source):
        raw = unquote(urlparse(source).path)
    elif _SCP_URL.match(source):
        raw = source.split(":", 1)[1]
    else:
        raw = source
    parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if parts and parts[-1].endswith(".git"):
        parts[-1] = parts[-1][: -len(".git")]
    parts = [p for p in parts if p]
    slug = "-".join(_UNSAFE.sub("_", p) for p in parts[-2:]).strip(".-")
    return slug or "repo"


def redact_url(text: str) -> str:
    """Drop `user:token@` from every `scheme://` URL in `text` (a bare URL or an error message that quotes one).

    Display only: git operations keep the real URL. A lone user name on ssh:// (`ssh://git@host`) is no secret
    and stays.
    """
    def strip(match: re.Match) -> str:
        scheme, userinfo = match.groups()
        if scheme.lower() == "ssh://" and ":" not in userinfo:
            return match.group(0)
        return scheme

    return _USERINFO.sub(strip, text)


def delivery_branch(run_id: str) -> str:
    return f"factory/{run_id}"


# A private repo must fail, not hang on a username prompt.
_NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0"}


def _checkout(repo: Path, ref: str) -> None:
    try:
        _git(repo, "checkout", "--detach", ref)
    except FactoryError as first:
        try:
            _git(repo, "checkout", "--detach", f"origin/{ref}")
        except FactoryError:
            raise first from None


def _exists(repo: Path, rev: str) -> bool:
    try:
        _git(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    except FactoryError:
        return False
    return True


def _normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url.endswith(".git"):
        url = url[: -len(".git")]
    return url.rstrip("/").casefold()


def _check_same_remote(clone: Path, source: str) -> None:
    """Two sources can share a slug (`github.com/acme/shop` on two hosts): never reuse the wrong clone."""
    try:
        origin = _git(clone, "remote", "get-url", "origin").strip()
    except FactoryError:
        origin = ""
    if _normalize_url(origin) != _normalize_url(source):
        raise FactoryError(
            f"workspace clone {clone} was cloned from {origin or '(no origin)'!r}, not from {source!r}: "
            "same repository name, different remote; remove that folder or use another workspace_root"
        )


def _select(clone: Path, ref: str | None) -> None:
    """Put the (never edited) workspace clone on `ref`, or on origin's current HEAD when there is none."""
    if ref:
        if _exists(clone, f"origin/{ref}"):  # a branch: prefer the fetched tip over a stale local branch
            _git(clone, "checkout", "--detach", f"origin/{ref}")
        else:  # a tag or a sha
            _checkout(clone, ref)
    elif _exists(clone, "origin/HEAD"):
        _git(clone, "checkout", "--detach", "origin/HEAD")


def _require_clean(repo: Path, ref: str) -> None:
    if _git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        raise FactoryError(
            f"{repo} has uncommitted changes; commit or stash them before using --ref {ref} "
            "(the factory never touches your working tree otherwise)"
        )


def resolve_repo(source: str, workspace_root: Path, ref: str | None = None) -> Pristine:
    if is_url(source):
        dest = workspace_root / repo_slug(source)
        if (dest / ".git").exists():
            _check_same_remote(dest, source)
            _git(dest, "fetch", "--all", "--tags", env=_NO_PROMPT)
            _select(dest, ref)  # after a fetch, so a stale local branch never wins
        else:
            workspace_root.mkdir(parents=True, exist_ok=True)
            _git(workspace_root, "clone", "-c", "core.autocrlf=false", source, str(dest), env=_NO_PROMPT)
            if ref:
                _select(dest, ref)
        return Pristine(path=dest, url=source)
    path = Path(source)
    if not (path / ".git").exists():
        raise FactoryError(f"not a git repository: {path}")
    if ref:
        _require_clean(path, ref)
        _checkout(path, ref)
    return Pristine(path=path, url=None)


def deliver_branch(run_repo: Path, pristine: Path, branch: str) -> None:
    """Point refs/heads/<branch> in the pristine repo at the run copy's HEAD.

    A fetch into a ref never touches the pristine HEAD or working tree.
    """
    _git(pristine, "fetch", str(run_repo), f"+HEAD:refs/heads/{branch}")


def push_branch(run_repo: Path, url: str, branch: str) -> None:
    _git(run_repo, "push", url, f"+HEAD:refs/heads/{branch}", env=_NO_PROMPT)


def push_target(run_repo: Path, url: str, target: str) -> tuple[bool, str, str]:
    """Fast-forward refs/heads/<target> on `url` to the run copy's HEAD, never forced. Returns (ok, reason, the
    target's sha before). Not pushed when the target moved since the run started (its tip is not in the run's
    history): a force push could drop someone's commit, and a merge would be a commit the factory did not test."""
    try:
        _git(run_repo, "fetch", url, f"refs/heads/{target}", env=_NO_PROMPT)
        remote = _git(run_repo, "rev-parse", "FETCH_HEAD").strip()
    except FactoryError as exc:
        return False, redact_url(f"cannot fetch {target}: {exc}")[:500], ""
    try:
        _git(run_repo, "merge-base", "--is-ancestor", remote, "HEAD")
    except FactoryError:
        return False, f"{target} moved since the run started ({remote[:7]} is not in the run's history)", remote
    if remote == _git(run_repo, "rev-parse", "HEAD").strip():
        return True, f"{target} already at this commit", remote
    try:
        _git(run_repo, "push", url, f"HEAD:refs/heads/{target}", env=_NO_PROMPT)
    except FactoryError as exc:
        return False, redact_url(f"push failed: {exc}")[:500], remote
    return True, "", remote
