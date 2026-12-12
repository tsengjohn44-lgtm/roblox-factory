"""Local git and coordinator fixtures. Never use a developer's repository or credentials."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from factory.config import load_config
from factory.models import AgentState, Assignment, Attempt, Job, JobType


@pytest.fixture
def git():
    def run(folder, *args):
        return subprocess.run(
            ["git", "-C", str(folder), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    return run


@pytest.fixture
def game(tmp_path, git, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / "test game"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "AGENTS.md").write_text("Keep fixture rules intact.")
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-m", "Initial fixture")
    return repo


@pytest.fixture
def factory_config():
    return load_config(Path(__file__).parents[1] / "config.example.yaml")


@pytest.fixture
def runner_config(factory_config):
    return factory_config


@pytest.fixture
def task(runner_config):
    def make(issue=7, *, agent="codex", kind=JobType.FEATURE, body="Implement the task."):
        now = datetime.now(UTC)
        job = Job("test-game", issue, kind, now, "Fix the bridge!", body)
        assignment = Assignment(job, agent, "standard")
        attempt = Attempt(
            f"try-{issue}", job.game, issue, agent, "standard", kind, now, brain=runner_config.brain
        )
        return assignment, attempt

    return make


@pytest.fixture
def now():
    return datetime(2026, 1, 5, 12, tzinfo=UTC)


@pytest.fixture
def agent(factory_config):
    def make(name, *, idle=True, reading=None, limited_until=None, probe_required=False):
        return AgentState(
            factory_config.agent_spec(name), idle, reading, limited_until, probe_required
        )

    return make


@pytest.fixture
def job(now):
    def make(kind=JobType.FEATURE, issue=1, *, created_at=now, **kwargs):
        return Job("game", issue, kind, created_at, **kwargs)

    return make
