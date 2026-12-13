"""Local git and coordinator fixtures. Never use a developer's repository or credentials."""

import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from factory import worktrees
from factory.config import load_config
from factory.github import ChangedFile, CheckRun, Comment, GitHubClient, Issue, Label, PullRequest
from factory.models import AgentState, Assignment, Attempt, Job, JobState, JobType
from factory.queue import mirror
from factory.store import Store
from factory.worktrees import branch_name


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


@pytest.fixture
def database(tmp_path):
    with Store(tmp_path / ".factory/factory.db") as store:
        yield store


@pytest.fixture
def local_origin(game, git, tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "--bare", str(game), str(origin))
    git(game, "remote", "add", "origin", str(origin))
    monkeypatch.setattr(worktrees, "github_origin", lambda _: "example/game")
    return origin


class FakeGitHub:
    """A mutable issue and PR backed by the M5 recordings and a local bare remote."""

    repo = "example/game"
    verified_files = GitHubClient.verified_files

    def __init__(self, origin, git):
        self.git = git
        self.origin = origin
        self.fixtures = Path(__file__).parent / "fixtures/github"
        self.issue = Issue.model_validate_json((self.fixtures / "issue.json").read_bytes())
        self.issues = {7: self.issue}
        self.add_labels(7, "type:feature", "agent-ready")
        self.pr = None
        self.pushes = []
        self.comments = []
        self.reviews = []
        self.inline = []
        self.checks = []
        self.files = [ChangedFile(filename="src/feature.py", status="modified")]
        self.merges = []
        self.changes = []

    def list_issues(self, *, label, state="open"):
        return [
            i
            for i in self.issues.values()
            if label in i.label_names and (state == "all" or i.state == state)
        ]

    def get_issue(self, number):
        return self.issues[number]

    def _set(self, number, names):
        labels = tuple(Label(name=name) for name in sorted(names))
        self.issues[number] = self.issues[number].model_copy(update={"labels": labels})
        return list(labels)

    def add_labels(self, number, *names):
        if hasattr(self, "changes"):
            self.changes.extend(names)
        return self._set(number, self.issues[number].label_names.union(names))

    def remove_label(self, number, name):
        assert name in self.issues[number].label_names
        return self._set(number, self.issues[number].label_names - {name})

    def upsert_pull_request(self, *, head, base, title, body):
        sha = self.git(self.origin, "rev-parse", head)
        self.pushes.append(sha)
        sample = PullRequest.model_validate_json((self.fixtures / "pull.json").read_bytes())
        self.pr = sample.model_copy(
            update={
                "head": head,
                "base": base,
                "head_sha": sha,
                "title": title,
                "body": body,
                "merged_at": None,
                "state": "open",
                "changed_files": len(self.files),
            }
        )
        self.checks = []
        return self.pr

    def get_pull_request(self, number):
        assert self.pr.number == number
        return self.pr

    def list_files(self, number):
        return self.files

    def check(self, conclusion, *, name="checks", text="", run_id=42):
        sample = TypeAdapter(list[dict[str, list[CheckRun] | int]]).validate_json(
            (self.fixtures / "checks.json").read_bytes()
        )[0]["check_runs"][0]
        return sample.model_copy(
            update={
                "id": run_id,
                "name": name,
                "conclusion": conclusion,
                "head_sha": self.pr.head_sha,
                "status": "completed" if conclusion else "in_progress",
                "text": text,
            }
        )

    def list_checks(self, head_sha):
        assert self.pr.head_sha == head_sha
        return self.checks

    def list_reviews(self, number):
        return self.reviews

    def list_review_comments(self, number):
        return self.inline

    def list_comments(self, number):
        return self.comments

    def comment(self, number, body):
        self.comments.append(Comment(id=1, body=body, created_at=datetime.now(UTC)))

    def failed_steps(self, run):
        return "fixture failure log"

    def merge_pull_request(self, number, *, expected_head, expected_base):
        assert expected_base == self.pr.base
        assert expected_head == self.pr.head_sha
        self.merges.append(expected_head)
        self.pr = self.pr.model_copy(update={"state": "closed", "merged_at": datetime.now(UTC)})
        return expected_head


@pytest.fixture
def remote(local_origin, git):
    return FakeGitHub(local_origin, git)


@pytest.fixture
def opened(remote, git):
    job = mirror(remote.repo, remote.get_issue(7), None)
    git(remote.origin, "branch", branch_name(job))
    pr = remote.upsert_pull_request(head=branch_name(job), base="main", title="T", body="")
    return replace(
        job,
        state=JobState.PR_OPEN,
        head_sha=pr.head_sha,
        pr_author="codex",
        pr_number=pr.number,
        assigned_agent="codex",
    )
