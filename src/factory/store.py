"""SQLite mirror of job state and the records needed for historical reports."""

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

from .models import (
    AgentSpec,
    AgentState,
    Attempt,
    BrainVersions,
    Job,
    JobState,
    JobType,
    QuotaReading,
)
from .redaction import redact

_MIGRATIONS = ("001_schema.sql", "002_metrics.sql", "003_daemon.sql", "004_reporting.sql")
SCHEMA_VERSION = len(_MIGRATIONS)


def _stamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _dates(row: sqlite3.Row, *names: str) -> dict:
    data = dict(row)
    for name in names:
        if data[name] is not None:
            data[name] = datetime.fromisoformat(data[name])
    return data


def _migrate(db: sqlite3.Connection) -> None:
    """Apply pending scripts atomically, serializing concurrent startup attempts."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database version {version} is newer than this factory")
        for number, name in enumerate(_MIGRATIONS[version:], start=version + 1):
            script = Path(__file__).with_name("migrations") / name
            # executescript implicitly commits an open transaction on Python 3.12.
            statement = ""
            for line in script.read_text(encoding="utf-8").splitlines(keepends=True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip():
                raise ValueError(f"incomplete migration in {name}")
            db.execute(f"PRAGMA user_version = {number}")


class Store:
    """Use as a context manager. Each write commits or rolls back as a unit."""

    def __init__(self, path: Path | str | None = None):
        if path is None:
            path = Path.home() / ".factory" / "factory.db"
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            _migrate(self.db)
        except Exception:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    def save_job(self, job: Job) -> None:
        """Refresh the issue snapshot without replacing a referenced row."""
        with self.db:
            self._write_job(job)

    def _write_job(self, job: Job) -> None:
        data = asdict(job)
        data.update(
            created_at=_stamp(job.created_at),
            merged_at=_stamp(job.merged_at),
            pr_created_at=_stamp(job.pr_created_at),
            labels=json.dumps(sorted(job.labels)),
            fix_logs=json.dumps(job.fix_logs),
        )
        self.db.execute(
            """
                INSERT INTO jobs (game, issue, job_type, created_at, title, body, state,
                                  labels, assigned_agent, pr_number, pr_author, merged_at,
                                  head_sha, pending_sha, fix_logs, escalation_reason, pr_created_at)
                VALUES (:game, :issue, :job_type, :created_at, :title, :body, :state,
                        :labels, :assigned_agent, :pr_number, :pr_author, :merged_at,
                        :head_sha, :pending_sha, :fix_logs, :escalation_reason, :pr_created_at)
                ON CONFLICT(game, issue) DO UPDATE SET
                    job_type=excluded.job_type, title=excluded.title, body=excluded.body,
                    state=excluded.state, labels=excluded.labels,
                    assigned_agent=excluded.assigned_agent, pr_number=excluded.pr_number,
                    pr_author=excluded.pr_author, merged_at=excluded.merged_at,
                    head_sha=excluded.head_sha, pending_sha=excluded.pending_sha,
                    fix_logs=excluded.fix_logs, escalation_reason=excluded.escalation_reason,
                    pr_created_at=excluded.pr_created_at
            """,
            data,
        )

    def get_job(self, game: str, issue: int) -> Job | None:
        row = self.db.execute(
            "SELECT * FROM jobs WHERE game=? AND issue=?", (game, issue)
        ).fetchone()
        if row is None:
            return None
        return self._job(row)

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        data = _dates(row, "created_at", "merged_at", "pr_created_at")
        data.update(
            labels=frozenset(json.loads(row["labels"])),
            fix_logs=tuple(json.loads(row["fix_logs"])),
            state=JobState(row["state"]),
            job_type=JobType(row["job_type"]),
        )
        return Job(**data)

    def jobs(self, game: str | None = None) -> list[Job]:
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE ? IS NULL OR game=? ORDER BY created_at, issue", (game, game)
        )
        return [self._job(row) for row in rows]

    def unfinished(self) -> list[Attempt]:
        ids = self.db.execute("SELECT id FROM attempts WHERE ended_at IS NULL")
        return [self.get_attempt(row["id"]) for row in ids]

    def agent_state(self, spec: AgentSpec, *, idle: bool) -> AgentState:
        limit = self.db.execute("SELECT * FROM agent_limits WHERE agent=?", (spec.name,)).fetchone()
        return AgentState(
            spec,
            idle,
            self.latest_reading(spec.name),
            datetime.fromisoformat(limit["limited_until"]) if limit else None,
            bool(limit and limit["probe_required"]),
        )

    def save_attempt(
        self,
        attempt: Attempt,
        *,
        job: Job | None = None,
        limited_until: datetime | None = None,
        probe_required: bool = False,
    ) -> None:
        """Start or finish an execution. Preserve its original assignment and policy versions."""
        data = asdict(attempt)
        brain = data.pop("brain")
        data.update(started_at=_stamp(attempt.started_at), ended_at=_stamp(attempt.ended_at))
        with self.db:
            if job is not None:
                if (job.game, job.issue) != (attempt.game, attempt.issue):
                    raise ValueError("mismatched job and attempt")
                self._write_job(job)
            if limited_until is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO agent_limits VALUES (?,?,?)",
                    (attempt.agent, _stamp(limited_until), probe_required),
                )
            elif attempt.outcome == "success" and attempt.model_tier == "cheap":
                # Keep the boundary so a pre-backoff gauge cannot block future work.
                self.db.execute(
                    """UPDATE agent_limits SET probe_required=0
                       WHERE agent=? AND limited_until<=?""",
                    (attempt.agent, data["started_at"]),
                )
            self.db.execute(
                """
                INSERT INTO brain_versions(scheduler, estimator, fixer)
                VALUES (:scheduler, :estimator, :fixer) ON CONFLICT DO NOTHING
            """,
                brain,
            )
            data["brain_id"] = self.db.execute(
                """
                SELECT id FROM brain_versions
                WHERE scheduler=:scheduler AND estimator=:estimator AND fixer=:fixer
            """,
                brain,
            ).fetchone()[0]
            result = self.db.execute(
                """
                INSERT INTO attempts (id, game, issue, agent, model_tier, job_type, started_at,
                                      ended_at, outcome, quota_before, quota_after, brain_id)
                VALUES (:id, :game, :issue, :agent, :model_tier, :job_type, :started_at,
                        :ended_at, :outcome, :quota_before, :quota_after, :brain_id)
                ON CONFLICT(id) DO UPDATE SET ended_at=excluded.ended_at,
                    outcome=excluded.outcome, quota_after=excluded.quota_after
                WHERE game=:game AND issue=:issue AND agent=:agent AND model_tier=:model_tier
                  AND job_type=:job_type AND started_at=:started_at AND brain_id=:brain_id
                  AND quota_before IS :quota_before
                  AND (ended_at IS NULL OR
                       (ended_at=:ended_at AND outcome=:outcome AND quota_after IS :quota_after))
            """,
                data,
            )
            if not result.rowcount:
                raise ValueError("attempt identity or completed outcome changed")

    def get_attempt(self, attempt_id: str) -> Attempt | None:
        row = self.db.execute(
            """
            SELECT a.*, b.scheduler, b.estimator, b.fixer
            FROM attempts a JOIN brain_versions b ON a.brain_id=b.id WHERE a.id=?
        """,
            (attempt_id,),
        ).fetchone()
        if row is None:
            return None
        data = _dates(row, "started_at", "ended_at")
        del data["brain_id"]
        data["brain"] = BrainVersions(
            data.pop("scheduler"), data.pop("estimator"), data.pop("fixer")
        )
        data["job_type"] = JobType(data["job_type"])
        return Attempt(**data)

    def save_reading(self, reading: QuotaReading) -> None:
        data = asdict(reading)
        for key in ("observed_at", "resets_at_5h", "resets_at_week"):
            data[key] = _stamp(data[key])
        with self.db:
            self.db.execute(
                """
                INSERT INTO quota_readings (agent, used_pct_5h, used_pct_week, resets_at_5h,
                                             resets_at_week, observed_at, source, trust)
                VALUES (:agent, :used_pct_5h, :used_pct_week, :resets_at_5h,
                        :resets_at_week, :observed_at, :source, :trust)
                ON CONFLICT(agent, observed_at, source) DO NOTHING
            """,
                data,
            )

    def latest_reading(self, agent: str) -> QuotaReading | None:
        row = self.db.execute(
            """
            SELECT * FROM quota_readings WHERE agent=? ORDER BY observed_at DESC, source LIMIT 1
        """,
            (agent,),
        ).fetchone()
        if row is None:
            return None
        return QuotaReading(**_dates(row, "observed_at", "resets_at_5h", "resets_at_week"))

    def record_check(
        self, game: str, pr: int, run_id: str, started_at: datetime, passed: bool
    ) -> None:
        """Record one completed run of all required checks. Use a distinct ID for each rerun."""
        with self.db:
            self.db.execute(
                """
                INSERT INTO checks(game, pr_number, run_id, started_at, passed) VALUES (?,?,?,?,?)
                ON CONFLICT(game, pr_number, run_id) DO NOTHING
            """,
                (game, pr, run_id, _stamp(started_at), passed),
            )

    def record_review(
        self, game: str, pr: int, review_id: str, submitted_at: datetime, state: str
    ) -> None:
        with self.db:
            self.db.execute(
                """
                INSERT INTO reviews(game, pr_number, review_id, submitted_at, state)
                VALUES (?,?,?,?,?) ON CONFLICT(game, pr_number, review_id) DO NOTHING
            """,
                (game, pr, review_id, _stamp(submitted_at), state.lower()),
            )

    def save_escaped_issues(self, game: str, issues: dict[int, datetime]) -> None:
        """Replace only a complete, successful playtest snapshot, including closed issues."""
        values = json.dumps({k: _stamp(v) for k, v in issues.items()}, sort_keys=True)
        with self.db:
            self.db.execute(
                """INSERT INTO playtest_snapshots VALUES (?,?)
                   ON CONFLICT(game) DO UPDATE SET escaped_json=excluded.escaped_json
                   WHERE escaped_json != excluded.escaped_json""",
                (game, values),
            )

    def log_time(self, game: str, minutes: int, logged_at: datetime, note: str = "") -> None:
        with self.db:
            self.db.execute(
                """
                INSERT INTO human_time(game, minutes, logged_at, note) VALUES (?,?,?,?)
            """,
                (game, minutes, _stamp(logged_at), redact(note)),
            )

    def mark_published(self, game: str, published_at: datetime) -> datetime:
        """Stop the clock once, even if the command is repeated."""
        with self.db:
            self.db.execute(
                """
                INSERT INTO publications(game, published_at) VALUES (?,?)
                ON CONFLICT(game) DO NOTHING
            """,
                (game, _stamp(published_at)),
            )
            row = self.db.execute(
                "SELECT published_at FROM publications WHERE game=?", (game,)
            ).fetchone()
            return datetime.fromisoformat(row["published_at"])

    def record_monthly_cost(self, at: datetime, dollars: float) -> None:
        """Snapshot the configured total subscription price for this UTC month."""
        month = _stamp(at)[:7]
        with self.db:
            self.db.execute(
                """
                INSERT INTO subscription_costs(month, dollars) VALUES (?,?)
                ON CONFLICT(month) DO UPDATE SET dollars=excluded.dollars
            """,
                (month, dollars),
            )
