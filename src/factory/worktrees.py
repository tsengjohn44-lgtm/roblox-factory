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


def _git(folder: Path, *args: str) -> str:
    # A coordinator started by a git hook can inherit another checkout's index or git dir.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(
        ["git", "-C", str(folder), *args],
        env=env,
        check=True,
        capture_output=True,
        text=True,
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


def prepare_worktree(repo: Path, job: Job, *, root: Path | None = None) -> Path:
    """Create a job branch at HEAD, or resume the same branch without losing pending edits."""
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
        args = [str(path), branch] if existing else ["-b", branch, str(path), "HEAD"]
        _git(repo, "worktree", "add", "--quiet", *args)
    return validate_worktree(repo, job, path)


def remove_worktree(repo: Path, job: Job, path: Path) -> None:
    """Remove a clean linked checkout only. Git keeps the branch and refuses dirty trees."""
    checkout = validate_worktree(repo, job, path)
    _git(repo, "worktree", "remove", str(checkout))
