"""Prepare a linked checkout without switching or cleaning the game's main checkout."""

import hashlib
import os
import re
import subprocess
from pathlib import Path

from .models import Job
from .redaction import redact


def branch_name(job: Job) -> str:
    if job.issue <= 0:
        raise ValueError("expected a positive issue number")
    slug = re.sub("[^a-z0-9]+", "-", redact(job.title).lower())[:60].strip("-") or "job"
    return f"agent/{job.issue}-{slug}"


def _git(folder: Path, *args: str, index: Path | None = None) -> str:
    # A coordinator started by a git hook can inherit another checkout's index or git dir.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(
        ["git", "-C", str(folder), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.rstrip("\n")


def _common_dir(folder: Path) -> Path:
    path = _git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(path).resolve(strict=True)


def validate_worktree(repo: Path, job: Job, path: Path) -> Path:
    """Require the root of a linked worktree for this repository and issue branch."""
    marker = path / ".git"
    if path.is_symlink() or marker.is_symlink() or not marker.is_file():
        raise ValueError("expected a linked worktree")
    path = path.resolve(strict=True)
    if (
        path == repo.resolve()
        or Path(_git(path, "rev-parse", "--show-toplevel")).resolve() != path
        or _common_dir(path) != _common_dir(repo)
        or _git(path, "branch", "--show-current") != branch_name(job)
    ):
        raise ValueError("checkout does not belong to this job")
    return path


def prepare_worktree(
    repo: Path, job: Job, *, root: Path | None = None, start: str = "HEAD"
) -> Path:
    """Create a job branch at a revision, or resume it without losing pending edits."""
    repo = repo.resolve(strict=True)
    if Path(_git(repo, "rev-parse", "--show-toplevel")).resolve() != repo:
        raise ValueError("expected the game repository root")
    branch = branch_name(job)
    root = root or Path.home() / ".codex/worktrees"
    project = hashlib.sha256(os.fsencode(repo)).hexdigest()[:12]
    parent = root / f"{project}-{branch.removeprefix('agent/')}"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if parent.is_symlink():
        raise ValueError("invalid worktree directory")
    path = parent.resolve() / repo.name
    if not path.exists() and not path.is_symlink():
        existing = _git(repo, "branch", "--list", branch)
        args = [str(path), branch] if existing else ["-b", branch, str(path), start]
        _git(repo, "worktree", "add", "--quiet", *args)
    return validate_worktree(repo, job, path)


def remove_worktree(repo: Path, job: Job, path: Path) -> None:
    """Remove a clean linked checkout only. Git keeps the branch and refuses dirty trees."""
    checkout = validate_worktree(repo, job, path)
    _git(repo, "worktree", "remove", str(checkout))


def github_origin(repo: Path) -> str:
    """Require a single, consistent GitHub.com fetch and push destination."""
    fetch = _git(repo, "remote", "get-url", "--all", "origin")
    push = _git(repo, "remote", "get-url", "--push", "--all", "origin")
    pattern = r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w-]+/[\w.-]+)"
    names = [re.fullmatch(pattern, url, re.ASCII) for url in (fetch, push)]
    if not all(names) or names[0][1].removesuffix(".git") != names[1][1].removesuffix(".git"):
        raise ValueError("expected a single GitHub origin")
    return names[0][1].removesuffix(".git")


def checkout(repo: Path, job: Job, base: str) -> tuple[Path, str]:
    """Start new branches at the remote base, never at arbitrary local HEAD."""
    if github_origin(repo) != job.game or base.startswith("-"):
        raise ValueError("unexpected origin or base")
    _git(repo, "check-ref-format", f"refs/heads/{base}")
    ref = f"refs/remotes/origin/{base}"
    _git(repo, "fetch", "--no-tags", "origin", f"+refs/heads/{base}:{ref}")
    path = prepare_worktree(repo, job, start=ref)
    before = _git(path, "rev-parse", "HEAD")
    if job.head_sha:
        _git(path, "merge-base", "--is-ancestor", job.head_sha, before)
    return path, before


def completed_head(repo: Path, job: Job, path: Path, before: str, base: str) -> str:
    """Pin a clean, new commit and inspect both sides of renames before any push."""
    path = validate_worktree(repo, job, path)
    sha = _git(path, "rev-parse", "HEAD")
    if before == sha or _git(path, "status", "--porcelain"):
        raise ValueError("expected a new commit and clean checkout")
    _git(path, "merge-base", "--is-ancestor", before, sha)
    changes = _git(
        path, "diff", "--name-only", "-z", "--no-renames", f"refs/remotes/origin/{base}...{sha}"
    )
    if not changes or any(p.partition("/")[0].casefold() == ".github" for p in changes.split("\0")):
        raise ValueError("protected or empty change")
    return sha


def push_job(repo: Path, job: Job) -> None:
    """Only push the exact checked commit to this issue's branch. Never force push."""
    if github_origin(repo) != job.game or not re.fullmatch("[0-9a-f]{40}", job.pending_sha or ""):
        raise ValueError("unexpected origin or commit")
    _git(repo, "push", "origin", f"{job.pending_sha}:refs/heads/{branch_name(job)}")
