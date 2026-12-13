"""Real local Git objects and a bare remote. Only the PR API is simulated."""

import subprocess
from datetime import timedelta
from unittest.mock import Mock

import pytest

from factory import cli, weekly
from factory.github import GitHubClient, GitHubError
from factory.metrics import Week
from factory.models import Job, JobType
from factory.store import Store

BRANCH = "reports/weekly/2026-02"
PATH = BRANCH + ".md"


@pytest.fixture
def coordinator(game, local_origin, git, monkeypatch, now):
    (game / "pyproject.toml").write_text('[project]\nname = "roblox-factory"\n')
    git(game, "add", "pyproject.toml")
    git(game, "commit", "-m", "Coordinator fixture")
    git(game, "push", "origin", "main")
    monkeypatch.setattr(weekly, "github_origin", lambda path: "example/factory")
    monkeypatch.setattr(cli, "utc_now", lambda: now)
    monkeypatch.chdir(game)
    upsert = Mock(return_value=Mock(number=91))
    monkeypatch.setattr(GitHubClient, "upsert_pull_request", upsert)
    return upsert


def test_weekly_cli_commits_only_report_and_reuses_pr(
    coordinator, game, git, local_origin, now, capsys
):
    with Store() as store:
        store.save_job(Job("owner/game", 3, JobType.PLAN, now - timedelta(hours=2)))
    assert cli.main(["log-time", "owner/game", "15", "private", "playtest notes"]) == 0
    assert cli.main(["mark-published", "owner/game"]) == 0
    git(game, "switch", "-c", "unrelated")
    (game / "notes").write_text("unrelated topic")
    git(game, "add", "notes")
    git(game, "commit", "-m", "Unrelated")
    (game / "notes").write_text("staged")
    git(game, "add", "notes")
    (game / "notes").write_text("unstaged")
    before = git(game, "rev-parse", "HEAD")
    index = git(game, "write-tree")
    assert cli.main(["report", "--week"]) == 0
    output = capsys.readouterr().out
    assert "https://github.com/example/factory/pull/91" in output
    assert "private playtest notes" not in output
    report = (game / PATH).read_text()
    assert "| owner/game | — | — | 0 | 15 | 2h |" in report
    assert "playtest notes" not in report
    assert git(local_origin, "diff", "--name-only", "main", BRANCH) == PATH
    assert git(local_origin, "show", BRANCH + ":" + PATH) == report.strip()
    assert git(game, "rev-parse", "HEAD") == before
    assert git(game, "branch", "--show-current") == "unrelated"
    assert git(game, "write-tree") == index
    assert (game / "notes").read_text() == "unstaged"
    assert coordinator.call_args.kwargs["head"] == BRANCH
    assert coordinator.call_args.kwargs["base"] == "main"
    sha = git(local_origin, "rev-parse", BRANCH)
    assert cli.main(["report", "--week"]) == 0
    assert git(local_origin, "rev-parse", BRANCH) == sha
    assert cli.main(["log-time", "owner/game", "2"]) == 0
    assert cli.main(["report", "--week"]) == 0
    assert git(local_origin, "rev-parse", BRANCH + "^") == sha
    assert "| 17 | 2h |" in git(local_origin, "show", BRANCH + ":" + PATH)


def test_weekly_safely_retries_pr_timeout(coordinator, game, git, now, local_origin):
    coordinator.side_effect = [GitHubError("timeout"), Mock(number=7)]
    week = Week.containing(now)
    with pytest.raises(GitHubError):
        weekly.weekly_pr(game, week, "report")
    sha = git(local_origin, "rev-parse", BRANCH)
    target, url = weekly.weekly_pr(game, week, "report")
    assert target == game / PATH and url.endswith("/7")
    assert git(local_origin, "rev-parse", BRANCH) == sha
    git(local_origin, "update-ref", "refs/heads/main", sha)
    assert weekly.weekly_pr(game, week, "report") == (target, None)
    assert coordinator.call_count == 2


def test_refuses_local_edits_and_unrelated_branch(coordinator, game, git, now):
    path = game / PATH
    path.parent.mkdir(parents=True)
    path.write_text("my notes")
    with pytest.raises(weekly.ReportError, match="edits"):
        weekly.weekly_pr(game, Week.containing(now), "new report")
    assert path.read_text() == "my notes"
    (game / "extra").write_text("unrelated")
    git(game, "add", "extra")
    git(game, "commit", "-m", "Unrelated change")
    git(game, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    with pytest.raises(weekly.ReportError, match="unexpected changes"):
        weekly.weekly_pr(game, Week.containing(now), "new report")
    coordinator.assert_not_called()


def test_rejects_game_repository_and_symlinks(game, now, coordinator, tmp_path):
    (game / "pyproject.toml").write_text('[project]\nname="game"')
    with pytest.raises(weekly.ReportError, match="coordinator"):
        weekly.weekly_pr(game, Week.containing(now), "report")
    (game / "pyproject.toml").write_text('[project]\nname="roblox-factory"')
    (game / "reports").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(weekly.ReportError, match="symbolic link"):
        weekly.weekly_pr(game, Week.containing(now), "report")
    coordinator.assert_not_called()


def test_cli_record_and_display_without_config_or_external_actions(
    tmp_path, monkeypatch, now, capsys
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=AssertionError("unexpected subprocess"))
    )
    monkeypatch.setattr(cli, "utc_now", lambda: now)
    assert cli.main(["log-time", "demo", "17", "test", "token=private-value"]) == 0
    assert cli.main(["mark-published", "demo"]) == 0
    monkeypatch.setattr(cli, "utc_now", lambda: now + timedelta(days=10))
    assert cli.main(["mark-published", "demo"]) == 0
    assert cli.main(["report"]) == 0
    out = capsys.readouterr().out
    assert out.count(now.isoformat()) == 2
    assert "All time" in out and "private-value" not in out
    with Store() as store:
        row = store.db.execute("SELECT * FROM human_time").fetchone()
        assert row["note"] == "test [REDACTED]" and row["minutes"] == 17
        assert store.db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
    assert not (tmp_path / "reports").exists()


@pytest.mark.parametrize(
    "game,minutes",
    [("bad\nname", "3"), ("game", "0"), ("game", "-1"), ("a/..", "1"), ("game", str(2**63))],
)
def test_invalid_log_entries(tmp_path, monkeypatch, game, minutes):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main(["log-time", game, minutes]) == 1
    with Store() as store:
        assert not store.db.execute("SELECT * FROM human_time").fetchall()
