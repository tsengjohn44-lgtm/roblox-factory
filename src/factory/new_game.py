"""Materialize an adapter template. Only explicit live creation talks to GitHub."""

import os
import re
import shutil
import subprocess
from pathlib import Path

from .config import Config
from .github import GitHubClient, GitHubError
from .interfaces import PlatformAdapter
from .worktrees import _git


def _gh(*args: str, cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    try:
        result = subprocess.run(
            ["gh", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=120,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise GitHubError("GitHub repository setup failed") from None
    return result.stdout.strip()


def _render(adapter: PlatformAdapter, target: Path, owner: str) -> None:
    """Reserve the output directory exclusively and substitute literal template tokens."""
    source = adapter.template_dir()
    if not source.is_dir():
        raise ValueError("missing game template")
    target.mkdir(mode=0o700)
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink():
            raise ValueError("unexpected link inside template")
        destination = target / relative
        if path.is_dir():
            destination.mkdir()
        else:
            data = path.read_bytes()
            data = data.replace(b"__GAME_NAME__", target.name.encode())
            data = data.replace(b"__GAME_OWNER__", owner.encode())
            destination.write_bytes(data)
            shutil.copymode(path, destination)
    (target / ".factory-platform").write_text(adapter.name + "\n", encoding="utf-8")


def new_game(
    name: str,
    adapter: PlatformAdapter,
    parent: Path,
    *,
    dry_run: bool,
    config: Config | None = None,
) -> Path:
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}", name):
        raise ValueError("invalid game name")
    target = parent.resolve(strict=True) / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    if dry_run:
        _render(adapter, target, "game-owner")
        return target

    if config is None:
        raise ValueError("live creation requires configuration")
    owner = _gh("api", "user", "--jq", ".login", cwd=parent)
    if not re.fullmatch("[a-zA-Z0-9-]+", owner):
        raise GitHubError("invalid GitHub login")
    github = GitHubClient(f"{owner}/{name}")
    _render(adapter, target, owner)
    _git(target, "init", "-b", "main")
    _git(target, "add", "--", ".")
    _git(target, "commit", "-m", "Initialize game from factory template")
    _gh(
        "repo",
        "create",
        github.repo,
        "--private",
        "--source=.",
        "--remote=origin",
        "--push",
        cwd=target,
    )
    github.protect_main(adapter.required_ci_checks())
    github.bootstrap_labels(config)
    return target
