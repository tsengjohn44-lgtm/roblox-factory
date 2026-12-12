"""Coordinator tests with a local bare remote, fixed clock and no live providers."""

import fcntl
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

import pytest

from factory.daemon import Daemon, cost_sample, roster
from factory.github import ChangedFile, GitHubError
from factory.models import Attempt, BrainVersions, JobState, JobType, QuotaReading
from factory.queue import mirror
from factory.runners.fake import FakeAgent


@pytest.fixture
def daemon(factory_config, database, remote, game, now):
    runners = {agent: Mock(spec=FakeAgent) for agent in factory_config.agents}
    for runner in runners.values():
        runner.poll.return_value = None
    return Daemon(factory_config, database, remote, game, runners, [], clock=lambda: now)


def test_parallel_capacity_busy_agents_pause_and_approval_withdrawal(daemon, remote):
    for number in (8, 9):
        remote.issues[number] = remote.get_issue(7).model_copy(update={"number": number})
    daemon.step()
    assert set(daemon.active) == {7, 8}
    assert {r.attempt.agent for r in daemon.active.values()} == {"claude", "codex"}
    daemon.step()
    assert len(daemon.store.unfinished()) == 2
    runner = daemon.runners["claude"]
    attempt = daemon.active[7].attempt
    remote.remove_label(7, "agent-ready")
    runner.poll.return_value = replace(attempt, outcome="cancelled", ended_at=daemon.clock())
    daemon.step()
    runner.stop.assert_called_once_with(attempt.id)
    assert 7 not in daemon.active and not remote.pushes
    assert "factory:running" not in remote.get_issue(7).label_names
    runner.poll.return_value = None
    daemon.step()
    assert set(daemon.active) == {8, 9}


def test_pause_skips_whole_cycle_and_prevents_mid_poll_launch(daemon, remote, monkeypatch):
    flag = daemon.home / "PAUSE"
    sensor = Mock()
    sensor.read.return_value = None
    daemon.sensors = [sensor]
    flag.touch()
    daemon.step()
    sensor.read.assert_not_called()
    assert not daemon.store.jobs()
    flag.unlink()
    get = remote.get_issue

    def pause(number):
        flag.touch()
        return get(number)

    monkeypatch.setattr(remote, "get_issue", pause)
    daemon.step()
    sensor.read.assert_called_once()
    assert not daemon.active and not daemon.store.unfinished()


def test_foreground_stops_before_next_poll_and_disallows_second_daemon(daemon, monkeypatch):
    with (daemon.home / "daemon.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            daemon.run()
    step = Mock(side_effect=(daemon.home / "STOP").touch)
    monkeypatch.setattr(daemon, "step", step)
    daemon.run()
    step.assert_called_once()


@pytest.mark.parametrize("saved", [True, False])
def test_orphan_recovery_from_labels_and_store(daemon, remote, saved):
    remote.add_labels(7, "factory:running", "factory:assigned:claude")
    if saved:
        job = mirror(remote.repo, remote.get_issue(7), None)
        job = replace(job, state=JobState.RUNNING, assigned_agent="claude")
        daemon.store.save_attempt(
            Attempt(
                "orphan",
                remote.repo,
                7,
                "claude",
                "standard",
                job.job_type,
                daemon.clock(),
                BrainVersions(),
            ),
            job=job,
        )
    for agent in daemon.config.agents:
        daemon.store.save_reading(
            QuotaReading(agent, 100, 0, None, None, daemon.clock(), "fake", 1)
        )
    daemon.step()
    job = daemon.store.get_job(remote.repo, 7)
    assert job.state == JobState.REQUEUED and job.assigned_agent is None
    assert remote.get_issue(7).label_names == remote.issue.label_names | {
        "type:feature",
        "agent-ready",
    }
    if saved:
        assert daemon.store.get_attempt("orphan").outcome == "cancelled"
    assert not daemon.store.unfinished()


def test_no_assignment_from_failed_snapshot(daemon, remote, monkeypatch):
    daemon.store.save_job(mirror(remote.repo, remote.get_issue(7), None))
    monkeypatch.setattr(remote, "list_issues", Mock(side_effect=GitHubError("secret")))
    daemon.step()
    assert not daemon.active and "secret" not in daemon.log_path.read_text()


def test_protected_path_blocks_retry_and_merge_once(daemon, remote, opened):
    daemon.store.save_job(opened)
    remote.files = [ChangedFile(filename="foo", status="renamed", previous_filename=".github/ci")]
    remote.checks = [remote.check("success")]
    daemon.step()
    daemon.step()
    assert not remote.merges and not daemon.active
    assert "needs-jonathan" in remote.get_issue(7).label_names
    assert len(remote.comments) == 1


def test_baseline_escalates_after_retry_even_after_comment_timeout(
    daemon, remote, opened, monkeypatch
):
    daemon.store.save_job(replace(opened, fix_logs=("prior failure",)))
    remote.checks = [remote.check("failure", text="private details")]
    comment = remote.comment

    def timeout(number, body):
        comment(number, body)
        raise GitHubError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(remote, "comment", timeout)
        daemon.step()
    daemon.step()
    assert daemon.store.get_job(remote.repo, 7).state == JobState.ESCALATED
    assert "agent-ready" not in remote.get_issue(7).label_names
    assert not daemon.active and len(remote.comments) == 1
    assert "Completed automatic fixes: 1" in remote.comments[0].body
    assert "private details" not in remote.comments[0].body


@pytest.mark.parametrize("known", [False, True])
def test_limit_during_fix_does_not_spend_retry_and_preserves_backoff(
    daemon, remote, opened, known, now
):
    daemon.store.save_job(opened)
    remote.checks = [remote.check("failure", text="fix this")]
    deadline = now + timedelta(minutes=20 if known else daemon.config.default_backoff_minutes)
    reading = QuotaReading("codex", 10, 0, deadline if known else None, None, now, "fixture", 1)
    daemon.store.save_reading(reading)
    daemon.step()
    attempt = daemon.active[7].attempt
    assert attempt.agent == "codex" and attempt.job_type == JobType.FIX
    runner = daemon.runners["codex"]
    runner.poll.return_value = replace(attempt, outcome="limit", ended_at=now)
    daemon.step()
    assert daemon.store.get_job(remote.repo, 7).state == JobState.REQUEUED
    assert not daemon.store.get_job(remote.repo, 7).fix_logs
    daemon.step()
    assert not daemon.active
    agent = next(a for a in roster(daemon.config, daemon.store, now) if a.spec.name == "codex")
    assert agent.limited_until == deadline and agent.probe_required == (not known)
    daemon.clock = lambda: deadline
    runner.poll.return_value = None
    daemon.step()
    assert daemon.active[7].attempt.model_tier == "cheap"
    assert "factory:fixing:1" in remote.get_issue(7).label_names


def test_cost_sample_uses_duration_when_counter_resets(now):
    a = Attempt(
        "a",
        "game",
        7,
        "codex",
        "standard",
        JobType.FEATURE,
        now,
        BrainVersions(),
        quota_before=90,
        quota_after=1,
        ended_at=now + timedelta(minutes=15),
        outcome="success",
    )
    assert cost_sample(a).source == "duration"
    assert cost_sample(a).cost_pct == 5
    measured = cost_sample(replace(a, quota_after=94))
    assert measured.source == "gauge" and measured.cost_pct == 4


def test_launch_error_redacted_and_escalated(daemon, remote):
    daemon.runners["claude"].start.side_effect = ValueError("secret=private-value")
    daemon.step()
    assert not daemon.store.unfinished() and not daemon.active
    assert "needs-jonathan" in remote.get_issue(7).label_names
    assert "private-value" not in daemon.log_path.read_text() + remote.comments[0].body


def test_review_assignment_excludes_pr_author(daemon, remote, opened):
    daemon.store.save_job(opened)
    remote.add_labels(7, "factory:assigned:codex")
    remote.issues[8] = remote.issue.model_copy(update={"number": 8, "body": "Review PR #4"})
    remote.add_labels(8, "agent-ready", "type:review")
    daemon.step()
    assert daemon.active[8].attempt.agent == "claude"
    assert daemon.store.get_job(remote.repo, 8).pr_author is None


def test_failed_comment_after_launch_error_is_retried(daemon, remote, monkeypatch):
    daemon.runners["claude"].start.side_effect = ValueError("secret=private")
    with monkeypatch.context() as patch:
        patch.setattr(remote, "comment", Mock(side_effect=GitHubError("timeout")))
        daemon.step()
    daemon.step()
    assert len(remote.comments) == 1 and not daemon.active
    assert "needs-jonathan" in remote.get_issue(7).label_names


def test_backoff_releases_stale_exhausted_gauge_for_one_probe(daemon, remote, now):
    store = daemon.store
    issue = mirror(remote.repo, remote.get_issue(7), None)
    deadline = now + timedelta(hours=1)
    attempt = Attempt(
        "limited",
        remote.repo,
        7,
        "codex",
        "standard",
        JobType.FEATURE,
        now,
        BrainVersions(),
        ended_at=now,
        outcome="limit",
    )
    store.save_attempt(attempt, job=issue, limited_until=deadline, probe_required=True)
    raw = QuotaReading("codex", 100, None, None, None, now, "fixture", 1)
    store.save_reading(raw)

    def codex(at):
        return next(a for a in roster(daemon.config, store, at) if a.spec.name == "codex")

    assert daemon.policies.estimator.remaining(codex(now), now) == 0
    agent = codex(deadline)
    assert agent.probe_required and daemon.policies.estimator.remaining(agent, deadline) > 0
    store.save_attempt(
        replace(
            attempt,
            id="probe",
            model_tier="cheap",
            started_at=deadline,
            ended_at=deadline,
            outcome="success",
        )
    )
    assert not codex(deadline).probe_required
    assert codex(deadline).reading.used_pct_5h is None
    assert store.latest_reading("codex") == raw
    fresh = replace(raw, observed_at=deadline + timedelta(minutes=1))
    store.save_reading(fresh)
    assert codex(fresh.observed_at).reading.used_pct_5h == 100


def test_playtest_snapshot_includes_closed_issues_without_approval(daemon, remote, monkeypatch):
    issue = remote.get_issue(7)
    merged = replace(
        mirror(remote.repo, issue, None),
        issue=42,
        state=JobState.MERGED,
        labels=frozenset(),
        merged_at=issue.created_at - timedelta(hours=1),
    )
    daemon.store.save_job(merged)
    remote.remove_label(7, "agent-ready")
    remote.add_labels(7, "punch", "escaped")
    remote.issues[7] = remote.get_issue(7).model_copy(update={"state": "closed"})
    remote.issues[8] = remote.get_issue(7).model_copy(update={"state": "open", "number": 8})
    remote.issues[9] = issue.model_copy(update={"number": 9})
    remote.remove_label(9, "agent-ready")
    remote.add_labels(9, "escaped")
    daemon.step()
    assert [
        row[0] for row in daemon.store.db.execute("SELECT issue FROM escaped_issues ORDER BY issue")
    ] == [7, 8]
    assert daemon.store.jobs() == [merged]
    assert not daemon.active and not remote.comments
    with monkeypatch.context() as patch:
        patch.setattr(remote, "list_issues", Mock(side_effect=GitHubError("timeout")))
        daemon.step()
        assert daemon.store.db.execute("SELECT bugs FROM escaped_bugs").fetchone()[0] == 2
    remote.remove_label(7, "escaped")
    remote.remove_label(8, "punch")
    daemon.step()
    assert not daemon.store.db.execute("SELECT * FROM escaped_bugs").fetchall()
    assert not daemon.active
