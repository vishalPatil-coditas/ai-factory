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


def delivery_branch(run_id: str) -> str:
    return f"factory/{run_id}"


def _checkout(repo: Path, ref: str) -> None:
    try:
        _git(repo, "checkout", "--detach", ref)
    except FactoryError as first:
        try:
            _git(repo, "checkout", "--detach", f"origin/{ref}")
        except FactoryError:
            raise first from None


def resolve_repo(source: str, workspace_root: Path, ref: str | None = None) -> Pristine:
    if is_url(source):
        dest = workspace_root / repo_slug(source)
        if (dest / ".git").exists():
            _git(dest, "fetch", "--all", "--tags")
        else:
            workspace_root.mkdir(parents=True, exist_ok=True)
            _git(
                workspace_root, "clone", "-c", "core.autocrlf=false", source, str(dest)
            )
        pristine = Pristine(path=dest, url=source)
    else:
        path = Path(source)
        if not (path / ".git").exists():
            raise FactoryError(f"not a git repository: {path}")
        pristine = Pristine(path=path, url=None)
    if ref:
        _checkout(pristine.path, ref)
    return pristine


def deliver_branch(run_repo: Path, pristine: Path, branch: str) -> None:
    """Point refs/heads/<branch> in the pristine repo at the run copy's HEAD.

    A fetch into a ref never touches the pristine HEAD or working tree.
    """
    _git(pristine, "fetch", str(run_repo), f"+HEAD:refs/heads/{branch}")


def push_branch(run_repo: Path, url: str, branch: str) -> None:
    _git(run_repo, "push", url, f"+HEAD:refs/heads/{branch}")
