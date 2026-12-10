import subprocess
from pathlib import Path

import pytest

from factory.errors import FactoryError
from factory.intake import (
    Pristine,
    deliver_branch,
    delivery_branch,
    is_url,
    push_branch,
    repo_slug,
    resolve_repo,
)
from factory.workspace import head, snapshot


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout.strip()


def commit_file(repo: Path, name: str, text: str = "x\n") -> str:
    (repo / name).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "--no-verify", "-m", f"add {name}")
    return git(repo, "rev-parse", "HEAD")


def has_commit(repo: Path, sha: str) -> bool:
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=repo,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        ("https://github.com/acme/shop.git", True),
        ("http://example.com/acme/shop", True),
        ("ssh://git@github.com/acme/shop.git", True),
        ("git@github.com:acme/shop.git", True),
        ("file:///tmp/repo", True),
        ("C:\\work\\repo", False),
        ("/home/me/repo", False),
        ("./repo", False),
        ("repo", False),
    ],
)
def test_is_url_cases(source, expected):
    assert is_url(source) is expected


@pytest.mark.parametrize(
    "source,expected",
    [
        ("github.com/acme/shop.git", "acme-shop"),
        ("https://github.com/acme/shop.git", "acme-shop"),
        ("https://github.com/acme/shop/", "acme-shop"),
        ("git@github.com:acme/shop.git", "acme-shop"),
        ("ssh://git@github.com:2222/acme/shop.git", "acme-shop"),
        ("https://github.com/shop.git", "shop"),
        ("file:///C:/Users/me/my%20repo", "me-my_repo"),
        ("https://github.com/a b/c$d.git", "a_b-c_d"),
    ],
)
def test_repo_slug_cases(source, expected):
    assert repo_slug(source) == expected


def test_delivery_branch():
    assert delivery_branch("20261210-120000-req") == "factory/20261210-120000-req"


def test_resolve_url_clones_then_fetches(mini_repo, tmp_path):
    url = mini_repo.as_uri()
    ws = tmp_path / "workspace"

    first = resolve_repo(url, ws)
    assert isinstance(first, Pristine)
    assert first.url == url
    assert first.path == ws / repo_slug(url)
    assert (first.path / "calc.py").is_file()
    marker = first.path / ".git" / "marker"
    marker.write_text("kept", encoding="utf-8")

    new_sha = commit_file(mini_repo, "extra.py")
    assert not has_commit(first.path, new_sha)

    second = resolve_repo(url, ws)
    assert second.path == first.path
    assert marker.exists()  # not re-cloned
    assert has_commit(second.path, new_sha)


def test_resolve_path_returns_given_repo(mini_repo, tmp_path):
    p = resolve_repo(str(mini_repo), tmp_path / "workspace")
    assert p.path == mini_repo
    assert p.url is None
    assert not (tmp_path / "workspace").exists()


def test_resolve_path_not_git_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(FactoryError):
        resolve_repo(str(plain), tmp_path / "workspace")
    with pytest.raises(FactoryError):
        resolve_repo(str(tmp_path / "missing"), tmp_path / "workspace")


def test_resolve_ref_checks_out(mini_repo, tmp_path):
    first = head(mini_repo)
    git(mini_repo, "tag", "v1")
    commit_file(mini_repo, "later.py")
    url = mini_repo.as_uri()

    p = resolve_repo(url, tmp_path / "workspace", ref="v1")
    assert head(p.path) == first
    assert not (p.path / "later.py").exists()


def test_resolve_ref_falls_back_to_origin_branch(mini_repo, tmp_path):
    url = mini_repo.as_uri()
    ws = tmp_path / "workspace"
    resolve_repo(url, ws)
    git(mini_repo, "checkout", "-b", "topic")
    topic_sha = commit_file(mini_repo, "topic.py")

    p = resolve_repo(url, ws, ref="topic")  # no local branch "topic": uses origin/topic
    assert head(p.path) == topic_sha


def test_resolve_path_with_ref(mini_repo, tmp_path):
    first = head(mini_repo)
    commit_file(mini_repo, "later.py")
    p = resolve_repo(str(mini_repo), tmp_path / "workspace", ref=first)
    assert p.path == mini_repo
    assert head(mini_repo) == first


def test_resolve_missing_ref_raises(mini_repo, tmp_path):
    with pytest.raises(FactoryError):
        resolve_repo(str(mini_repo), tmp_path / "workspace", ref="no-such-ref")


def test_deliver_branch_leaves_pristine_head_and_status(mini_repo, tmp_path):
    run_repo = tmp_path / "run" / "repo"
    git(tmp_path, "clone", str(mini_repo), str(run_repo))
    git(run_repo, "config", "user.name", "factory")
    git(run_repo, "config", "user.email", "factory@localhost")
    run_head = commit_file(run_repo, "feature.py")
    (mini_repo / "dirty.txt").write_text("untracked\n", encoding="utf-8")
    before = snapshot(mini_repo)

    deliver_branch(run_repo, mini_repo, "factory/x")

    assert snapshot(mini_repo) == before
    assert git(mini_repo, "rev-parse", "factory/x") == run_head

    # a second delivery moves the branch forward
    run_head2 = commit_file(run_repo, "feature2.py")
    deliver_branch(run_repo, mini_repo, "factory/x")
    assert git(mini_repo, "rev-parse", "factory/x") == run_head2
    assert snapshot(mini_repo) == before


def test_deliver_branch_bad_pristine_raises(mini_repo, tmp_path):
    with pytest.raises(FactoryError):
        deliver_branch(mini_repo, tmp_path / "missing", "factory/x")


def test_push_branch_to_file_url(mini_repo, tmp_path):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(bare))
    run_head = commit_file(mini_repo, "feature.py")

    push_branch(mini_repo, bare.as_uri(), "factory/x")
    assert git(bare, "rev-parse", "refs/heads/factory/x") == run_head

    run_head2 = commit_file(mini_repo, "feature2.py")
    push_branch(mini_repo, bare.as_uri(), "factory/x")
    assert git(bare, "rev-parse", "refs/heads/factory/x") == run_head2


def test_push_branch_failure_raises(mini_repo, tmp_path):
    with pytest.raises(FactoryError):
        push_branch(mini_repo, (tmp_path / "nope.git").as_uri(), "factory/x")
