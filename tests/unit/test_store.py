import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from factory import store
from factory.models import Attempt, BrainVersions, Job, JobState, JobType, QuotaReading
from factory.store import Store

NOW = datetime(2026, 11, 30, 23, tzinfo=UTC)
LATER = NOW + timedelta(minutes=10)
JOB = Job("game-a", 1, JobType.PLAN, NOW, "Example", "Body", labels=frozenset({"must-fix"}))
ATTEMPT = Attempt(
    "one",
    JOB.game,
    1,
    "claude",
    "strong",
    JOB.job_type,
    NOW,
    BrainVersions(estimator="human"),
    quota_before=12,
)


@pytest.fixture
def db():
    with Store(":memory:") as database:
        yield database


def test_restart_and_round_trip(tmp_path):
    path = tmp_path / "factory" / "factory.db"
    done = replace(ATTEMPT, ended_at=LATER, outcome="success", quota_after=19.5)
    updated = replace(
        JOB,
        assigned_agent="claude",
        state=JobState.MERGED,
        pr_number=5,
        pr_author="claude",
        merged_at=LATER,
    )
    with Store(path) as db:
        assert db.get_job(JOB.game, 1) is None and db.get_attempt("one") is None
        db.save_job(JOB)
        db.save_attempt(ATTEMPT)
        assert db.get_attempt("one") == ATTEMPT
        db.save_job(updated)
        db.save_attempt(done)
        db.save_attempt(done)
        with pytest.raises(ValueError, match="identity"):
            db.save_attempt(ATTEMPT)
        with pytest.raises(ValueError, match="identity"):
            db.save_attempt(replace(done, brain=BrainVersions()))
    with Store(path) as db:
        assert db.get_job(JOB.game, 1) == updated
        assert db.get_attempt("one") == done
        assert db.db.execute("SELECT count(*) FROM brain_versions").fetchone()[0] == 1
        assert db.db.execute("SELECT usage_pct FROM usage_per_task").fetchone()[0] == 7.5
        assert db.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_rollback_orphan_and_invalid_time(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.save_attempt(ATTEMPT)
    assert db.db.execute("SELECT count(*) FROM brain_versions").fetchone()[0] == 0
    with pytest.raises(ValueError, match="timezone"):
        db.save_job(replace(JOB, created_at=NOW.replace(tzinfo=None)))
    db.save_job(JOB)
    with pytest.raises(sqlite3.IntegrityError):
        db.save_attempt(replace(ATTEMPT, ended_at=NOW - timedelta(seconds=1), outcome="failure"))


@pytest.mark.parametrize("version", [1, 2, 3])
def test_upgrade_and_newer_database(tmp_path, monkeypatch, version):
    path = tmp_path / "db"
    with monkeypatch.context() as m:
        m.setattr(store, "_MIGRATIONS", store._MIGRATIONS[:version])
        with Store(path) as db:
            # Seed the historical row shape independently of the current writer.
            with db.db:
                db.db.execute(
                    """INSERT INTO jobs
                       (game, issue, job_type, created_at, title, body, state, labels)
                       VALUES ('game-a', 1, 'plan', ?, 'Example', 'Body', 'queued', '["must-fix"]')
                    """,
                    (NOW.isoformat(),),
                )
    with Store(path) as db:
        assert db.get_job(JOB.game, 1) == JOB
        updated = replace(
            JOB, head_sha="a" * 40, pending_sha="b" * 40, fix_logs=("failure",), pr_created_at=LATER
        )
        db.save_job(updated)
        assert db.get_job(JOB.game, 1) == updated
        assert db.db.execute("SELECT count(*) FROM usage_per_task").fetchone()[0] == 0
        db.db.execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError, match="newer"):
        Store(path)


def test_failed_migration_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "db"
    bad_script = tmp_path / "bad.sql"
    bad_script.write_text("CREATE TABLE partial (id INTEGER);\nINVALID SQL;\n")
    monkeypatch.setattr(store, "_MIGRATIONS", (*store._MIGRATIONS, str(bad_script)))
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT name FROM sqlite_schema").fetchall() == []
    finally:
        conn.close()


def test_reading_order_and_idempotence(db):
    assert db.latest_reading("claude") is None
    reading = QuotaReading("claude", 0, None, LATER, None, NOW, "fixture", 0.9)
    db.save_reading(reading)
    db.save_reading(reading)
    earlier = (NOW - timedelta(hours=1)).astimezone(timezone(timedelta(hours=7)))
    db.save_reading(replace(reading, observed_at=earlier))
    assert db.latest_reading("claude") == reading
    assert db.db.execute("SELECT count(*) FROM quota_readings").fetchone()[0] == 2


def test_first_run_and_reviews(db):
    for number, pr in enumerate([9, 9, 10, 11], start=1):
        db.save_job(replace(JOB, issue=number, pr_number=pr))
    db.save_job(replace(JOB, game="game-b", pr_number=9))
    db.record_check("game-a", 9, "rerun", LATER, True)
    db.record_check("game-a", 9, "first", NOW, False)
    db.record_check("game-a", 10, "first", NOW, True)
    db.record_check("game-b", 9, "first", NOW, True)
    db.record_review("game-a", 9, "first", NOW, "CHANGES_REQUESTED")
    db.record_review("game-a", 9, "first", NOW, "CHANGES_REQUESTED")
    db.record_review("game-a", 9, "second", LATER, "approved")
    rows = db.db.execute("SELECT * FROM first_pass_check_rate ORDER BY game").fetchall()
    assert [tuple(row) for row in rows] == [("game-a", 3, 1, 1 / 3), ("game-b", 1, 1, 1)]
    assert tuple(db.db.execute("SELECT * FROM review_rejection_rate").fetchone()) == (
        "game-a",
        2,
        1,
        0.5,
    )


def test_time_publication_and_escaped_bugs(db):
    db.save_job(replace(JOB, state=JobState.MERGED, merged_at=NOW))
    for number, (game, at, labels) in enumerate(
        [
            ("game-a", LATER, ["punch", "escaped"]),
            ("game-a", LATER, ["punch"]),
            ("game-a", NOW, ["punch", "escaped"]),
            ("game-b", LATER, ["punch", "escaped"]),
        ],
        start=2,
    ):
        db.save_job(
            replace(
                JOB,
                issue=number,
                created_at=at,
                game=game,
                job_type=JobType.FIX,
                labels=frozenset(labels),
            )
        )
    assert [tuple(r) for r in db.db.execute("SELECT * FROM escaped_bugs")] == [("game-a", 1)]
    db.log_time(JOB.game, 7, NOW, "test's note")
    db.log_time(JOB.game, 3, LATER)
    assert db.db.execute("SELECT minutes FROM human_minutes_per_game").fetchone()[0] == 10
    db.save_job(replace(JOB, issue=6, created_at=LATER))
    assert db.db.execute("SELECT seconds FROM idea_to_publish_time").fetchone()[0] is None
    db.mark_published(JOB.game, LATER)
    db.mark_published(JOB.game, LATER + timedelta(days=1))
    assert db.db.execute("SELECT seconds FROM idea_to_publish_time").fetchone()[0] == 600


def test_monthly_share_and_missing_usage(db):
    december = NOW + timedelta(days=1)
    db.record_monthly_cost(NOW, 60)
    db.record_monthly_cost(december, 75)
    db.save_job(JOB)
    db.save_job(replace(JOB, game="game-b"))
    db.save_attempt(replace(ATTEMPT, quota_after=1, ended_at=LATER, outcome="limit"))
    db.save_attempt(replace(ATTEMPT, id="two", ended_at=LATER, outcome="timeout"))
    db.save_attempt(replace(ATTEMPT, id="three", game="game-b"))
    db.save_attempt(replace(ATTEMPT, id="four", started_at=december))
    assert [r[0] for r in db.db.execute("SELECT usage_pct FROM usage_per_task")] == [None, None]
    rows = db.db.execute("SELECT * FROM dollars_per_game ORDER BY month,game")
    assert [tuple(r) for r in rows] == [
        ("game-a", "2026-11", 2, 40),
        ("game-b", "2026-11", 1, 20),
        ("game-a", "2026-12", 1, 75),
    ]
