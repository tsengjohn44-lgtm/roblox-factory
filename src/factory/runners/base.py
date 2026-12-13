"""Launch one detached tmux server and named window per attempt."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from ..config import Config
from ..models import AgentSpec, Assignment, Attempt
from ..redaction import redact
from ..worktrees import prepare_worktree, validate_worktree
from .prompts import render_prompt


def runner_environment() -> dict[str, str]:
    # Subscription CLIs use their own saved login. Never forward keys or a parent git context.
    keep = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR", "SHELL")
    return {key: os.environ[key] for key in keep if key in os.environ}


@dataclass
class _Run:
    attempt: Attempt
    temp: tempfile.TemporaryDirectory

    @property
    def directory(self) -> Path:
        return Path(self.temp.name)

    def tmux(self, *args: str) -> int:
        return _tmux(self.directory, *args)


def _tmux(directory: Path, *args: str) -> int:
    return subprocess.run(
        ["tmux", "-L", directory.name, "-f", "/dev/null", *args],
        env=runner_environment(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    ).returncode


def cancel_workers(home: Path) -> None:
    """Signal all factory supervisors, even if the daemon is blocked in gh or has died."""
    pending = []
    for marker in home.glob("factory-*/supervised"):
        directory = marker.parent
        if directory.is_symlink():
            continue
        try:
            (directory / "cancel").touch()
            pending.append(directory)
        except FileNotFoundError:
            continue  # The daemon already reaped this worker.
    deadline = time.monotonic() + 3
    for directory in pending:
        while directory.exists() and not (directory / "result").exists():
            if _tmux(directory, "has-session") != 0:
                break
            if time.monotonic() >= deadline:
                _tmux(directory, "kill-session", "-t", "factory")
                break
            time.sleep(0.05)


class TmuxRunner:
    """Asynchronous AgentRunner bound to one game repository and provider."""

    agent: ClassVar[str]
    noninteractive: ClassVar[str]

    def __init__(self, config: Config, repo: Path, *, home: Path | None = None):
        self.config = config
        self.repo = repo.resolve(strict=True)
        self.home = (home or Path.home() / ".factory").resolve()
        self.timeout_seconds = config.timeout_minutes * 60
        self._running: dict[str, _Run] = {}

    def launch(
        self,
        assignment: Assignment,
        attempt: Attempt,
        *,
        root: Path | None = None,
        failure_log: str = "",
        review_comments: str = "",
    ) -> Path:
        """Prepare the checkout and render the stage before calling the protocol's start."""
        path = prepare_worktree(self.repo, assignment.job, root=root)
        prompt = render_prompt(
            assignment.job, path, failure_log=failure_log, review_comments=review_comments
        )
        self.start(assignment, attempt, path, prompt)
        return path

    @classmethod
    def validate_command(cls, spec: AgentSpec, model: str) -> None:
        """Check the same launch constraints for doctor and for each assignment."""
        if model == "<model>" or model.startswith("-"):
            raise ValueError("configure a model name for the selected tier")
        if (
            Path(spec.cmd[0]).name != cls.agent
            or (spec.cmd[0] != cls.agent and not Path(spec.cmd[0]).is_absolute())
            or cls.noninteractive not in spec.cmd[1:]
            or spec.cmd.count("{model}") != 1
        ):
            raise ValueError("expected the non-interactive agent command with a {model} argument")
        for arg in spec.cmd[1:]:
            flag, _, value = arg.partition("=")
            if flag.startswith(("-C", "--dangerously-")) or flag in {
                "--cd",
                "--add-dir",
                "--worktree",
                "--cwd",
                "--workspace",
                "--yolo",
            }:
                raise ValueError("agent command overrides checkout or permissions")
            if (value or flag) in {"danger-full-access", "bypassPermissions"}:
                raise ValueError("agent command overrides permissions")

    def command(self, assignment: Assignment, prompt: str) -> list[str]:
        """Substitute entire argv elements only. No shell interprets issue text."""
        spec = self.config.agent_spec(self.agent)
        model = spec.tiers[assignment.model_tier]
        self.validate_command(spec, model)
        values = {"{model}": model, "{prompt}": prompt}
        return [values.get(arg, arg) for arg in spec.cmd]

    def start(self, assignment: Assignment, attempt: Attempt, worktree: Path, prompt: str) -> None:
        job = assignment.job
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", attempt.id)
            or (attempt.game, attempt.issue, attempt.job_type)
            != (job.game, job.issue, job.job_type)
            or assignment.agent != self.agent
            or attempt.agent != assignment.agent
            or attempt.model_tier != assignment.model_tier
            or attempt.outcome is not None
            or attempt.ended_at is not None
        ):
            raise ValueError("invalid attempt for this assignment")
        path = validate_worktree(self.repo, job, worktree)
        prompt = redact(prompt)
        if prompt.startswith("-"):
            prompt = "# Task\n\n" + prompt
        command = self.command(assignment, prompt)
        log = self.home / "logs/attempts" / f"{attempt.id}.log"
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        run = _Run(attempt, tempfile.TemporaryDirectory(prefix="factory-", dir=self.home))
        try:
            # Keep the prompt out of tmux's command string and the game checkout.
            (run.directory / "request").write_text(
                json.dumps(
                    {
                        "argv": command,
                        "worktree": str(path),
                        "timeout": self.timeout_seconds,
                        "log": str(log),
                        "patterns": self.config.agents[self.agent].limit_patterns,
                    }
                ),
                encoding="utf-8",
            )
            # Exclusive creation also prevents reusing an attempt ID or following a symlink.
            os.close(os.open(log, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            (run.directory / "supervised").touch()
            code = run.tmux(
                "new-session",
                "-d",
                "-s",
                "factory",
                "-n",
                f"{self.agent}-{job.issue}",
                "-c",
                str(path),
                sys.executable,
                "-I",
                "-m",
                "factory.runners._worker",
                str(run.directory),
            )
            if code:
                raise RuntimeError("tmux could not start the agent window")
        except Exception:
            run.temp.cleanup()
            raise
        self._running[attempt.id] = run

    def poll(self, attempt_id: str) -> Attempt | None:
        """Consume a terminal result once. A lost tmux server counts as a failure."""
        run = self._running[attempt_id]
        result = run.directory / "result"
        if not result.exists() and run.tmux("has-session") == 0:
            return None
        if result.exists():
            outcome = result.read_text(encoding="utf-8")
            ended = datetime.fromtimestamp(result.stat().st_mtime, UTC)
        else:
            outcome = "cancelled" if (run.directory / "cancel").exists() else "failure"
            ended = datetime.now(UTC)
        del self._running[attempt_id]
        run.temp.cleanup()
        return replace(run.attempt, outcome=outcome, ended_at=ended)

    def stop(self, attempt_id: str) -> None:
        """Ask the supervisor to kill the process group, retaining its result for poll."""
        run = self._running.get(attempt_id)
        if run is None:
            return
        (run.directory / "cancel").touch()
        deadline = time.monotonic() + 3
        while not (run.directory / "result").exists():
            if time.monotonic() >= deadline:
                run.tmux("kill-session", "-t", "factory")
                break
            time.sleep(0.05)
