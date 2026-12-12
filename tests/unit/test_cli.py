from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from factory import cli
from factory.models import Attempt, BrainVersions, JobState, JobType, QuotaReading
from factory.store import Store


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".factory"
    home.mkdir(exist_ok=True)
    (home / "config.yaml").write_bytes(
        (Path(__file__).parents[2] / "config.example.yaml").read_bytes()
    )
    return home


def test_switches_independent_of_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".factory"
    assert cli.main(["pause"]) == 0 and (home / "PAUSE").exists()
    assert not (home / "STOP").exists()
    assert cli.main(["stop"]) == 0 and (home / "STOP").exists()
    assert cli.main(["resume"]) == cli.main(["resume"]) == 0
    assert not (home / "STOP").exists() and not (home / "PAUSE").exists()
    assert not (home / "factory.db").exists()


def test_status_and_quota_from_snapshot(home, monkeypatch, job, now, capsys):
    monkeypatch.setattr(cli, "utc_now", lambda: now)
    later = now + timedelta(hours=1)
    with Store() as store:
        store.save_job(job(state=JobState.REQUEUED))
        store.save_reading(QuotaReading("claude", 24, 60, later, later, now, "test", 0.9))
        store.save_attempt(
            Attempt(
                "limit",
                "game",
                1,
                "codex",
                "cheap",
                JobType.FIX,
                now,
                BrainVersions(),
                outcome="limit",
                ended_at=now,
            ),
            limited_until=later,
            probe_required=True,
        )
    cli.main(["pause"])
    assert cli.main(["status"]) == 0
    status = capsys.readouterr().out
    assert "requeued=1" in status and "Paused" in status
    assert later.isoformat() in status
    assert cli.main(["quota"]) == 0
    quota = capsys.readouterr().out
    assert "claude\tidle\t24%\t60%\t76%" in quota
    assert "codex\tidle\tunknown\tunknown\t0%" in quota and "cheap" in quota
    assert "agy\tidle\tunknown\tunknown\t50%" in quota
    assert "Jobs" not in quota


def test_run_wires_cli_to_real_components(home, game, git, monkeypatch):
    git(game, "remote", "add", "origin", "git@github.com:example/game.git")
    run = Mock()
    monkeypatch.setattr(cli.Daemon, "run", lambda self: run(self))
    assert (
        cli.main(
            [
                "run",
                "--repo",
                str(game),
                "--base",
                "trunk",
                "--required-check",
                "lint",
                "--required-check",
                "tests",
            ]
        )
        == 0
    )
    daemon = run.call_args.args[0]
    assert daemon.queue.base == "trunk" and daemon.required == {"lint", "tests"}
    assert daemon.github.repo == "example/game" and daemon.home == home
    assert set(daemon.runners) == {"claude", "codex", "agy"}
    assert len(daemon.sensors) == 3


def test_config_diagnostics_do_not_echo_secrets(home, capsys):
    (home / "config.yaml").write_text("token: private-value")
    assert cli.main(["status"]) == 1
    assert "private-value" not in capsys.readouterr().err
