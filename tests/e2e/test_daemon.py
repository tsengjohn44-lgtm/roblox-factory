"""Exercise the real supervisor, local git transport and SQLite with a fake GitHub."""

import json
import time
from datetime import UTC, datetime
from unittest.mock import Mock

from factory.cli import main
from factory.daemon import Daemon
from factory.github import GitHubError
from factory.models import BrainVersions, JobState, JobType, QuotaReading
from factory.runners.fake import FakeAgent
from factory.store import Store


def complete(daemon):
    deadline = time.monotonic() + 15
    try:
        daemon.step()
        while daemon.active and time.monotonic() < deadline:
            time.sleep(0.05)
            daemon.step()
        assert not daemon.active
    finally:
        daemon.shutdown()


def test_limit_handoff_failed_check_author_fix_restart_and_merge(
    factory_config, game, git, tmp_path, remote
):
    runners = {
        "claude": FakeAgent(
            factory_config, game, agent="claude", stderr="Usage limit reached", exit_code=1
        ),
        "codex": FakeAgent(factory_config, game),
    }
    sensor = Mock()
    sensor.read.side_effect = lambda: QuotaReading(
        "codex", 10 + sensor.read.call_count, 40, None, None, datetime.now(UTC), "fake", 1
    )
    with Store() as store:
        daemon = Daemon(factory_config, store, remote, game, runners, [sensor])
        complete(daemon)
        assert store.get_job(remote.repo, 7).state == JobState.REQUEUED
        assert "factory:running" not in remote.get_issue(7).label_names
        assert not remote.pushes
        complete(daemon)
        job = store.get_job(remote.repo, 7)
        assert job.state == JobState.PR_OPEN
        assert job.pr_author == "codex" and job.pr_number == remote.pr.number
        assert remote.pushes == [job.head_sha]
        daemon.step()
        assert store.get_job(remote.repo, 7).state == JobState.CHECKING
        assert not remote.merges
        remote.checks = [remote.check("failure", text="Bridge regression\ntoken=private-value")]
        complete(daemon)
        assert "factory:fixing:1" in remote.changes
        assert len(set(remote.pushes)) == 2
        assert not remote.merges
        assert "factory:fixing:1" not in remote.get_issue(7).label_names
        prompt = git(remote.origin, "show", f"{remote.pr.head}:fake-job-7-fix.txt")
        assert "Bridge regression" in prompt and "private-value" not in prompt
        assert git(remote.origin, "rev-parse", remote.pr.head + "^") == job.head_sha

    with Store() as store:
        daemon = Daemon(factory_config, store, remote, game, runners, [sensor])
        remote.checks = [remote.check("success", run_id=43)]
        daemon.step()
        daemon.step()
        assert remote.merges == [remote.pushes[-1]]
        job = store.get_job(remote.repo, 7)
        assert job.state == JobState.MERGED and job.merged_at
        assert len(job.fix_logs) == 1 and "private-value" not in job.fix_logs[0]
        assert remote.get_issue(7).label_names == remote.issue.label_names | {"type:feature"}
        attempts = [
            store.get_attempt(r[0])
            for r in store.db.execute("SELECT id FROM attempts ORDER BY started_at")
        ]
        assert [(a.agent, a.job_type, a.outcome) for a in attempts] == [
            ("claude", JobType.FEATURE, "limit"),
            ("codex", JobType.FEATURE, "success"),
            ("codex", JobType.FIX, "success"),
        ]
        assert all(a.brain == BrainVersions() and a.ended_at for a in attempts)
        assert attempts[2].model_tier == "cheap"
        assert attempts[1].quota_after > attempts[1].quota_before
        assert store.db.execute("SELECT sum(passed), count(*) FROM checks").fetchone()[:] == (1, 2)
        assert not store.unfinished()
        assert git(game, "branch", "--show-current") == "main"
    log = (tmp_path / ".factory/logs/daemon.jsonl").read_text()
    assert "private-value" not in log
    assert {"started", "finished", "fix_retry", "merged"} <= {
        json.loads(line)["decision"] for line in log.splitlines()
    }


def test_stop_while_paused_cancels_live_window(factory_config, game, database, remote):
    runner = FakeAgent(factory_config, game, agent="claude", delay=60)
    daemon = Daemon(factory_config, database, remote, game, {"claude": runner}, [])
    try:
        daemon.step()
        live = daemon.active[7]
        assert main(["pause"]) == 0
        daemon.step()
        assert live == daemon.active[7]
        assert main(["stop"]) == 0
        assert (
            runner._running[live.attempt.id].tmux("has-session") != 0
            or (runner._running[live.attempt.id].directory / "result").read_text() == "cancelled"
        )
    finally:
        daemon.shutdown()
    assert database.get_attempt(live.attempt.id).outcome == "cancelled"
    assert database.get_job(remote.repo, 7).state == JobState.REQUEUED
    assert not remote.pushes


def test_restart_retries_uncertain_pr_write_without_new_attempt(
    factory_config, game, database, remote, monkeypatch
):
    runner = FakeAgent(factory_config, game, agent="claude")
    daemon = Daemon(factory_config, database, remote, game, {"claude": runner}, [])
    original = remote.upsert_pull_request

    def timed_out(**kwargs):
        original(**kwargs)
        raise GitHubError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(remote, "upsert_pull_request", timed_out)
        complete(daemon)
    assert database.get_job(remote.repo, 7).pending_sha == remote.pr.head_sha
    Daemon(factory_config, database, remote, game, {}, []).step()
    assert database.get_job(remote.repo, 7).pending_sha is None
    assert database.db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    assert len(set(remote.pushes)) == 1
