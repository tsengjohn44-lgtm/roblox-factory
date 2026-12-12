"""Real offline processes and linked git checkouts. No provider CLI is invoked."""

import time

import pytest

from factory.runners.fake import FakeAgent
from factory.worktrees import branch_name, remove_worktree


def finish(runner, attempt):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = runner.poll(attempt.id)
        if result is not None:
            return result
        time.sleep(0.05)
    runner.stop(attempt.id)
    pytest.fail("fake job did not finish")


def test_fake_agent_commits_only_on_the_job_branch(game, git, tmp_path, runner_config, task):
    assignment, attempt = task(body="Literal {issue_title} $(touch injected)\napi_key=dummy-value")
    original = git(game, "rev-parse", "HEAD")
    runner = FakeAgent(runner_config, game, stdout="out text", stderr="err text")
    tree = runner.launch(assignment, attempt)
    result = finish(runner, attempt)
    log = tmp_path / ".factory/logs/attempts/try-7.log"
    assert result.outcome == "success", log.read_text()
    assert result.ended_at >= attempt.started_at
    assert result.brain == attempt.brain
    assert "out text" in log.read_text() and "err text" in log.read_text()
    assert log.stat().st_mode & 0o077 == 0
    assert git(game, "rev-parse", "HEAD") == original
    assert git(game, "status", "--porcelain") == ""
    assert not (tree / "injected").exists()
    branch = branch_name(assignment.job)
    assert branch == "agent/7-fix-the-bridge"
    assert git(game, "rev-parse", branch + "^") == original
    assert git(game, "log", "-1", "--format=%s", branch) == "Complete fake job"
    content = git(game, "show", f"{branch}:fake-job-7.txt")
    assert "Literal {issue_title} $(touch injected)" in content
    assert "Keep fixture rules intact." in content
    assert "dummy-value" not in content
    remove_worktree(game, assignment.job, tree)
    assert git(game, "rev-parse", branch) != original


@pytest.mark.parametrize(
    ("message", "expected"), [("custom window full", "limit"), ("usage limit reached", "failure")]
)
def test_runner_uses_configured_patterns(game, runner_config, task, tmp_path, message, expected):
    assignment, attempt = task()
    runner_config.agents["codex"].limit_patterns = [r"(?i)CUSTOM window full"]
    runner = FakeAgent(runner_config, game, stderr=message + "\ntoken=private-value", exit_code=1)
    runner.launch(assignment, attempt)
    assert finish(runner, attempt).outcome == expected
    assert "private-value" not in (tmp_path / ".factory/logs/attempts/try-7.log").read_text()


def test_timeout_without_polling(game, runner_config, task, tmp_path):
    assignment, attempt = task()
    runner = FakeAgent(runner_config, game, delay=30, stdout="running")
    runner.timeout_seconds = 0.5
    tree = runner.launch(assignment, attempt)
    # The worker must enforce the deadline even if the daemon never polls.
    deadline = time.monotonic() + 8
    while not list((tmp_path / ".factory").glob("factory-*/result")):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert runner.poll(attempt.id).outcome == "timeout"
    assert not (tree / "fake-job-7.txt").exists()


def test_stop_only_affects_one_attempt(game, runner_config, task, tmp_path):
    first, one = task()
    runner = FakeAgent(runner_config, game, delay=30, stdout="started")
    tree = runner.launch(first, one)
    other = FakeAgent(runner_config, game, delay=0.3, agent="claude")
    second, two = task(8, agent="claude")
    other.launch(second, two)
    deadline = time.monotonic() + 8
    while "started" not in (tmp_path / ".factory/logs/attempts/try-7.log").read_text():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert runner.poll(one.id) is None
    runner.stop(one.id)
    assert finish(runner, one).outcome == "cancelled"
    assert not (tree / "fake-job-7.txt").exists()
    assert finish(other, two).outcome == "success"


def test_lost_tmux_window_does_not_leave_the_agent_running(game, runner_config, task, tmp_path):
    assignment, attempt = task()
    runner = FakeAgent(runner_config, game, delay=1, stdout="started")
    tree = runner.launch(assignment, attempt)
    deadline = time.monotonic() + 8
    while "started" not in (tmp_path / ".factory/logs/attempts/try-7.log").read_text():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert runner._running[attempt.id].tmux("kill-session", "-t", "factory") == 0
    assert finish(runner, attempt).outcome == "failure"
    time.sleep(1.25)
    assert not (tree / "fake-job-7.txt").exists()
