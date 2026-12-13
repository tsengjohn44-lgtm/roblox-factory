"""Bounded readiness checks. Do not launch jobs or print provider responses."""

import os
import shutil
import sqlite3
import subprocess
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import Config, load_config
from .runners import RUNNERS
from .runners.base import runner_environment
from .sensors import AgyUsageSensor, ClaudeStatuslineSensor, CodexSessionsSensor
from .store import SCHEMA_VERSION


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    hint: str
    optional: bool = False


def _probe(*command: str, env: dict[str, str] | None = None) -> bool:
    try:
        result = subprocess.run(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return result.returncode == 0


def _database(path: Path) -> bool:
    if not path.is_file() or not os.access(path, os.W_OK):
        return False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION and db.execute(
                "PRAGMA quick_check"
            ).fetchone() == ("ok",)
    except sqlite3.Error:
        return False


def _providers(config: Config, home: Path) -> list[Check]:
    checks = []
    for name, agent in config.agents.items():
        if name not in RUNNERS:
            checks.append(Check("agent", False, "Use a supported agent in config.yaml."))
            continue
        binary = agent.cmd[0]
        valid = Path(binary).name == name and (binary == name or Path(binary).is_absolute())
        installed = valid and shutil.which(binary) is not None
        checks.append(
            Check(name, installed, f"Install {name} and check its command in config.yaml.")
        )
        spec = config.agent_spec(name)
        try:
            for model in spec.tiers.values():
                RUNNERS[name].validate_command(spec, model)
            ready = True
        except ValueError:
            ready = False
        checks.append(Check(f"{name} models", ready, "Set the command and all model tiers."))
        if name == "agy":
            # usage is also our only supported account probe. Do not query it twice.
            reading = AgyUsageSensor(config).read() if installed else None
            checks.append(
                Check(
                    "agy auth and agy_usage sensor",
                    reading is not None,
                    "Check login, agy usage on PATH and agy_model_group.",
                )
            )
            continue

        args = ("auth", "status") if name == "claude" else ("login", "status")
        checks.append(
            Check(
                f"{name} auth",
                installed and _probe(binary, *args, env=runner_environment()),
                f"Sign in with your subscription and check {name} {' '.join(args)}.",
            )
        )
        if name == "claude":
            reading = ClaudeStatuslineSensor(config, path=home / "quota/claude.json").read()
            stale = timedelta(minutes=config.stale_after_minutes)
            checks.append(
                Check(
                    "claude_statusline sensor",
                    reading is not None and datetime.now(UTC) - reading.observed_at <= stale,
                    "Check the hook and refresh the cache in a Claude session.",
                    optional=True,
                )
            )
        else:
            checks.append(
                Check(
                    "codex_sessions sensor",
                    CodexSessionsSensor(config).read() is not None,
                    "Check for a quota event under ~/.codex/sessions/.",
                    optional=True,
                )
            )
    return checks


def doctor(home: Path) -> int:
    checks = [
        Check("uv", _probe("uv", "--version"), "Install uv."),
        Check("git", _probe("git", "--version"), "Install Git."),
        Check("gh", _probe("gh", "--version"), "Install GitHub CLI."),
        Check(
            "gh auth",
            _probe("gh", "auth", "status", "--active", "--hostname", "github.com"),
            "Run gh auth login for github.com and check network access.",
        ),
        Check(
            "tmux",
            _probe(
                "tmux",
                "-L",
                f"factory-check-{uuid.uuid4().hex}",
                "-f",
                "/dev/null",
                "new-session",
                "-d",
                "-s",
                "check",
                "/usr/bin/true",
                env=runner_environment(),
            ),
            "Install tmux and check permission to create a detached session.",
        ),
        Check(
            "factory directories",
            all(
                path.is_dir() and os.access(path, os.W_OK | os.X_OK)
                for path in (home, home / "logs", home / "logs/attempts", home / "quota")
            ),
            "Run factory init and check write access to ~/.factory/.",
        ),
        Check(
            "factory.db", _database(home / "factory.db"), "Check the database and run factory init."
        ),
    ]
    try:
        config = load_config(home / "config.yaml")
    except (OSError, ValueError):
        config = None
    checks.append(
        Check(
            "config.yaml", config is not None, "Run factory init or correct ~/.factory/config.yaml."
        )
    )
    if config is not None:
        checks.extend(_providers(config, home))

    for check in checks:
        if check.passed:
            print(f"PASS {check.name}")
        else:
            suffix = " (optional)" if check.optional else ""
            print(f"FAIL {check.name}{suffix} — {check.hint}")
    return int(any(not check.passed and not check.optional for check in checks))
