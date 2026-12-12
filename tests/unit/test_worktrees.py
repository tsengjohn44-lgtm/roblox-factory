import subprocess
from dataclasses import replace

import pytest

from factory.worktrees import (
    branch_name,
    checkout,
    completed_head,
    github_origin,
    prepare_worktree,
    remove_worktree,
    validate_worktree,
)


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("---", "job"),
        ("../../ Bad : Name.lock ☃ /.", "bad-name-lock"),
        ("A" * 100, "a" * 60),
        ("fix token=private-data", "fix-redacted"),
    ],
)
def test_branch_name(task, title, slug):
    assignment, _ = task()
    assert branch_name(replace(assignment.job, title=title)) == f"agent/7-{slug}"


def test_resume_existing_branch_without_resetting_edits(game, git, task):
    job = task()[0].job
    path = prepare_worktree(game, job)
    (path / "pending.txt").write_text("uncommitted")
    assert prepare_worktree(game, job) == path
    with pytest.raises(subprocess.CalledProcessError):
        remove_worktree(game, job, path)
    assert (path / "pending.txt").read_text() == "uncommitted"
    git(path, "add", "pending.txt")
    git(path, "commit", "-m", "job edit")
    remove_worktree(game, job, path)
    assert not path.exists()
    restored = prepare_worktree(game, job)
    assert (restored / "pending.txt").read_text() == "uncommitted"
    assert git(game, "branch", "--show-current") == "main"


def test_reject_checkout_for_another_job_or_repository(game, git, tmp_path, task):
    job = task()[0].job
    path = prepare_worktree(game, job)
    with pytest.raises(ValueError):
        validate_worktree(game, task(8)[0].job, path)
    unrelated = tmp_path / "other"
    unrelated.mkdir()
    git(unrelated, "init")
    with pytest.raises(ValueError):
        validate_worktree(unrelated, job, path)
    git(path, "switch", "--detach")
    with pytest.raises(ValueError):
        prepare_worktree(game, job)


def test_nested_directory_cannot_create_branch_in_parent_repo(game, git, task):
    subdir = game / "subdir"
    subdir.mkdir()
    with pytest.raises(ValueError, match="repository root"):
        prepare_worktree(subdir, task()[0].job)
    assert not git(game, "branch", "--list", "agent/*")


def test_refuse_symlink_or_unrelated_files_at_target(game, tmp_path, task):
    job = task()[0].job
    path = prepare_worktree(game, job)
    remove_worktree(game, job, path)
    path.symlink_to(game, target_is_directory=True)
    with pytest.raises(ValueError):
        prepare_worktree(game, job)
    path.unlink()
    path.mkdir()
    marker = path / "safe"
    marker.write_text("preserve me")
    with pytest.raises(ValueError):
        prepare_worktree(game, job)
    assert marker.read_text() == "preserve me"


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:owner/game.git",
        "https://github.com/owner/game",
        "ssh://git@github.com/owner/game.git",
    ],
)
def test_infer_github_repo_and_reject_mismatched_push(game, git, url):
    git(game, "remote", "add", "origin", url)
    assert github_origin(game) == "owner/game"
    git(game, "remote", "set-url", "--push", "origin", "https://github.com/owner/wrong.git")
    with pytest.raises(ValueError):
        github_origin(game)


def test_check_commits_before_any_push(game, git, local_origin, job):
    issue = replace(job(), game="example/game")
    path, before = checkout(game, issue, "main")
    with pytest.raises(ValueError):
        completed_head(game, issue, path, before, "main")
    (path / ".github").mkdir()
    (path / ".github/config.yml").write_text("no")
    git(path, "add", ".github")
    git(path, "commit", "-m", "Protected")
    with pytest.raises(ValueError):
        completed_head(game, issue, path, before, "main")
    assert not git(local_origin, "branch", "--list", "agent/*")
