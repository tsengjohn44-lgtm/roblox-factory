"""Report boundaries, counts and attribution from the same SQLite views used by production."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from factory.metrics import Week, render_report
from factory.models import Attempt, BrainVersions, Job, JobState, JobType

START = datetime(2025, 12, 29, tzinfo=UTC)  # ISO 2026-W01
END = START + timedelta(days=7)
WEEK = Week.containing(START)
SECOND = timedelta(seconds=1)
PLAN = Job(
    "owner/a",
    1,
    JobType.PLAN,
    START - timedelta(days=2),
    title="private title",
    body="private body",
    pr_number=10,
    pr_created_at=START,
    state=JobState.MERGED,
    merged_at=START,
)
ATTEMPT = Attempt(
    "a",
    PLAN.game,
    1,
    "claude",
    "strong",
    JobType.PLAN,
    START,
    BrainVersions(),
    quota_before=10,
    quota_after=14,
    ended_at=START + SECOND,
    outcome="success",
)


@pytest.fixture
def seeded(database):
    database.save_job(PLAN)
    database.save_job(replace(PLAN, issue=2, job_type=JobType.FEATURE, pr_number=11))
    database.save_job(replace(PLAN, issue=3, job_type=JobType.FEATURE, pr_number=12))
    database.save_job(Job("owner/b", 1, JobType.FIX, START))
    database.save_attempt(ATTEMPT)
    database.save_attempt(
        replace(
            ATTEMPT,
            id="b",
            outcome="limit",
            quota_after=2,
            brain=BrainVersions(scheduler="human", fixer="human"),
        )
    )
    database.save_attempt(
        replace(
            ATTEMPT,
            id="c",
            game="owner/b",
            job_type=JobType.FIX,
            model_tier="cheap",
            quota_after=10,
        )
    )
    database.record_check(PLAN.game, 10, "first", START, False)
    database.record_check(PLAN.game, 10, "rerun", START + SECOND, True)
    database.record_check(PLAN.game, 11, "first", START, True)
    database.record_review(PLAN.game, 10, "1", START, "CHANGES_REQUESTED")
    database.record_review(PLAN.game, 10, "2", START, "approved")
    database.record_review(PLAN.game, 10, "2", START, "approved")
    database.log_time(PLAN.game, 7, START, "not for a public report")
    database.log_time(PLAN.game, 9, END - SECOND)
    database.mark_published(PLAN.game, START + timedelta(minutes=30))
    database.record_monthly_cost(START, 60)
    database.save_escaped_issues(PLAN.game, {8: START, 9: START + SECOND})
    return database


@pytest.mark.parametrize("week", [None, WEEK])
def test_seven_metrics_and_mixed_policy_comparison(seeded, week):
    report = render_report(seeded, week=week)
    assert report == render_report(seeded, week=week)
    assert "| owner/a | 33.3% (1/3) | 50.0% (1/2) | 1 | 16 | 2d 30m |" in report
    assert "| owner/b | — | — | 0 | 0 | — |" in report
    assert "| claude | plan | 2 | 1 | 4.00% |" in report
    assert "| claude | fix | 1 | 1 | 0.00% |" in report
    assert "| 2025-12 | owner/a | 2 | $40.00 |" in report
    assert "| 2025-12 | owner/b | 1 | $20.00 |" in report
    assert "| baseline | baseline | baseline | 2 | 100.0% (2/2) | 0 | 2 | 2.00% |" in report
    assert "| human | baseline | human | 1 | 0.0% (0/1) | 1 | 0 | Unknown |" in report
    assert "private" not in report and "not for a public report" not in report


def test_iso_boundaries_and_full_month_denominators(seeded):
    before = START - SECOND
    seeded.log_time(PLAN.game, 100, before)
    seeded.log_time(PLAN.game, 100, END)
    seeded.record_review(PLAN.game, 11, "3", END, "approved")
    seeded.save_job(Job("owner/old", 4, JobType.TEST, before, pr_number=8, pr_created_at=before))
    seeded.record_check("owner/old", 8, "late-run", START, True)
    seeded.save_attempt(replace(ATTEMPT, id="early", game="owner/old", issue=4, started_at=before))
    seeded.save_attempt(replace(ATTEMPT, id="jan", started_at=END - SECOND, ended_at=END))
    seeded.save_attempt(replace(ATTEMPT, id="late", started_at=END, ended_at=None, outcome=None))
    seeded.record_monthly_cost(END, 80)
    text = render_report(seeded, week=WEEK)
    assert "2026-01" in text and "2025-12-29 through 2026-01-04 UTC" in text
    assert "owner/old" not in text
    assert "| owner/a | 33.3% (1/3) | 50.0% (1/2) | 1 | 16 | 2d 30m |" in text
    assert "| 2025-12 | owner/a | 2 | $30.00 |" in text
    assert "| 2026-01 | owner/a | 1 | $40.00 |" in text
    all_time = render_report(seeded)
    assert "| 2026-01 | owner/a | 2 | $80.00 |" in all_time
    assert "| owner/a | 33.3% (1/3) | 33.3% (1/3) | 1 | 216 | 2d 30m |" in all_time


def test_empty_incomplete_unknown_and_unrecorded_costs(database):
    assert render_report(database).count("No data for this period.") == 3
    database.save_job(PLAN)
    database.save_attempt(replace(ATTEMPT, quota_before=None))
    database.save_attempt(replace(ATTEMPT, id="running", outcome=None, ended_at=None))
    report = render_report(database)
    assert "| claude | plan | 1 | 0 | Unknown |" in report
    assert "| 2025-12 | owner/a | 2 | Unknown |" in report
    assert "Pending" in report and "comparison" not in report


def test_legacy_pr_dates_and_escaped_jobs_keep_pre_migration_meaning(database):
    database.save_job(replace(PLAN, pr_created_at=None))
    database.record_check(PLAN.game, 10, "first", START, True)
    database.save_job(
        Job(PLAN.game, 7, JobType.FIX, START + SECOND, labels=frozenset({"escaped", "punch"}))
    )
    assert "| owner/a | 100.0% (1/1) | — | 1 |" in render_report(database, week=WEEK)
    database.save_escaped_issues(PLAN.game, {7: START + SECOND})
    assert "| owner/a | 100.0% (1/1) | — | 1 |" in render_report(database, week=WEEK)
    database.save_escaped_issues(PLAN.game, {})
    assert "| owner/a | 100.0% (1/1) | — | 0 |" in render_report(database, week=WEEK)


def test_timezone_conversion_and_unknown_timezone():
    assert WEEK.monday == date(2025, 12, 29) and WEEK.key == "2026-01"
    assert Week.containing(START.astimezone(timezone(timedelta(hours=-5)))) == WEEK
    assert Week.containing(END).key == "2026-02"
    with pytest.raises(ValueError):
        Week.containing(START.replace(tzinfo=None))


def test_no_raw_credentials_or_multiline_cells(database):
    database.log_time("a|\n@bob <b> token=private-value", 2, START, "api_key=private-key")
    report = render_report(database)
    assert "private" not in report and "@bob" not in report and "<b>" not in report
    assert "&#124;" in report and "[REDACTED]" in report
    assert "private-key" not in database.db.execute("SELECT note FROM human_time").fetchone()[0]


def test_render_does_not_commit_pending_writes(database):
    database.db.execute("INSERT INTO publications VALUES (?,?)", ("sample", START.isoformat()))
    assert "sample" in render_report(database)
    database.db.rollback()
    assert "sample" not in render_report(database)
