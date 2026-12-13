"""Read one SQLite snapshot and render the seven factory metrics as Markdown."""

import html
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from .redaction import redact
from .store import Store


@dataclass(frozen=True)
class Week:
    """A UTC ISO week. The ISO year can differ from the calendar year."""

    monday: date

    @classmethod
    def containing(cls, at: datetime) -> "Week":
        if at.utcoffset() is None:
            raise ValueError("expected a timezone-aware timestamp")
        day = at.astimezone(UTC).date()
        return cls(day - timedelta(days=day.weekday()))

    @property
    def key(self) -> str:
        year, week, _ = self.monday.isocalendar()
        return f"{year:04d}-{week:02d}"

    @property
    def end(self) -> date:
        return self.monday + timedelta(days=7)


def _cell(value: object) -> str:
    text = html.escape(" ".join(redact(str(value)).split()), quote=False)
    return text.replace("|", "&#124;").replace("@", "&#64;").replace("`", "&#96;")


def _table(title: str, columns: tuple[str, ...], rows: Iterable[tuple]) -> list[str]:
    lines = [f"## {title}", ""]
    data = ["| " + " | ".join(map(_cell, row)) + " |" for row in rows]
    if data:
        lines += ["| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns), *data]
    else:
        lines.append("No data for this period.")
    return [*lines, ""]


def _usage(value: float | None) -> str:
    return "Unknown" if value is None else f"{value:.2f}%"


def _rate(count: int, total: int) -> str:
    return f"{count / total:.1%} ({count}/{total})" if total else "—"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "Pending"
    if seconds < 0:
        return "Invalid dates"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    parts = [(days, "d"), (hours, "h"), (minutes, "m"), (seconds, "s")]
    return " ".join(f"{n}{unit}" for n, unit in parts if n) or "0s"


def _game_rows(db: sqlite3.Connection, bounds: dict) -> list[tuple]:
    """Use lifetime views by default. Scope weekly events before aggregating them."""
    if bounds:
        checks = """
            SELECT game, count(*) AS total, sum(coalesce(passed, 0)) AS passed
            FROM pr_results WHERE opened_at >= :start AND opened_at < :end GROUP BY game
        """
        reviews = """
            SELECT game, count(*) AS total, sum(state = 'changes_requested') AS rejected
            FROM reviews WHERE submitted_at >= :start AND submitted_at < :end GROUP BY game
        """
        bugs = """
            SELECT game, count(*) AS bugs FROM escaped_issues
            WHERE created_at >= :start AND created_at < :end GROUP BY game
        """
        minutes = """
            SELECT game, sum(minutes) AS minutes FROM human_time
            WHERE logged_at >= :start AND logged_at < :end GROUP BY game
        """
        plans = """
            SELECT * FROM idea_to_publish_time
            WHERE coalesce(published_at, planned_at) >= :start
              AND coalesce(published_at, planned_at) < :end
        """
    else:
        checks = "SELECT * FROM first_pass_check_rate"
        reviews = "SELECT * FROM review_rejection_rate"
        bugs = "SELECT * FROM escaped_bugs"
        minutes = "SELECT * FROM human_minutes_per_game"
        plans = "SELECT * FROM idea_to_publish_time"

    def indexed(sql: str) -> dict[str, sqlite3.Row]:
        return {row["game"]: row for row in db.execute(sql, bounds)}

    first, rejected, escaped, logged, published = map(
        indexed, (checks, reviews, bugs, minutes, plans)
    )
    games = set(first) | set(rejected) | set(escaped) | set(logged) | set(published)
    for table, timestamp in (
        ("jobs", "created_at"),
        ("attempts", "started_at"),
        ("publications", "published_at"),
    ):
        sql = f"SELECT DISTINCT game FROM {table}"
        if bounds:
            sql += f" WHERE {timestamp} >= :start AND {timestamp} < :end"
        games.update(r[0] for r in db.execute(sql, bounds))
    return [
        (
            game,
            _rate(first[game]["passed"], first[game]["total"]) if game in first else "—",
            _rate(rejected[game]["rejected"], rejected[game]["total"]) if game in rejected else "—",
            escaped[game]["bugs"] if game in escaped else 0,
            logged[game]["minutes"] if game in logged else 0,
            _duration(published[game]["seconds"]) if game in published else "—",
        )
        for game in sorted(games)
    ]


def render_report(store: Store, *, week: Week | None = None) -> str:
    """Read all metrics consistently, without committing unrelated caller writes."""
    db = store.db
    db.execute("SAVEPOINT report_snapshot")
    try:
        return _render(db, week)
    finally:
        db.execute("RELEASE report_snapshot")


def _render(db: sqlite3.Connection, week: Week | None) -> str:
    bounds = {}
    period = ""
    lines = ["# Factory report · All time", ""]
    if week:
        # UTC date prefixes delimit [start, end) in the store's ISO timestamps.
        bounds = {"start": week.monday.isoformat(), "end": week.end.isoformat()}
        period = "WHERE a.started_at >= :start AND a.started_at < :end"
        lines = [
            f"# Factory report · {week.key}",
            "",
            f"{week.monday} through {week.end - timedelta(days=1)} UTC",
            "",
        ]

    lines += _table(
        "Game outcomes",
        (
            "Game",
            "First-pass check rate",
            "Review rejection rate",
            "Escaped bugs",
            "Human minutes",
            "Idea to publish",
        ),
        _game_rows(db, bounds),
    )
    usage = db.execute(
        f"""SELECT agent, job_type, count(*), count(usage_pct), avg(usage_pct)
            FROM usage_per_task a {period} GROUP BY agent, job_type ORDER BY agent, job_type""",
        bounds,
    )
    lines += _table(
        "Usage per task",
        ("Agent", "Job type", "Finished", "Measured", "Mean quota used"),
        (
            (agent, kind, total, measured, _usage(mean))
            for agent, kind, total, measured, mean in usage
        ),
    )
    lines += [
        "Only measured five-hour quota changes contribute to the mean. "
        "Missing readings and counter resets are unknown.",
        "",
    ]

    # Allocate just this week's share using the full calendar month's denominator.
    costs = db.execute(
        f"""SELECT d.month, d.game, count(*), d.dollars * count(*) / d.attempts
            FROM attempts a JOIN dollars_per_game d
              ON a.game = d.game AND substr(a.started_at, 1, 7) = d.month
            {period} GROUP BY d.month, d.game ORDER BY d.month, d.game""",
        bounds,
    )
    lines += _table(
        "Dollars per game",
        ("UTC month", "Game", "Attempts", "Allocated cost"),
        (
            (month, game, count, "Unknown" if dollars is None else f"${dollars:.2f}")
            for month, game, count, dollars in costs
        ),
    )
    lines += [
        "Each month's subscription cost is split across all attempts started that month. "
        "A missing cost snapshot is unknown.",
        "",
    ]

    policies = db.execute(
        f"""SELECT scheduler, estimator, fixer, count(*), sum(outcome = 'success'),
                   sum(outcome = 'limit'), count(usage_pct), avg(usage_pct)
            FROM usage_per_task u JOIN brain_versions b ON u.brain_id = b.id
            JOIN attempts a ON a.id = u.attempt_id
            {period}
            GROUP BY scheduler, estimator, fixer ORDER BY scheduler, estimator, fixer""",
        bounds,
    ).fetchall()
    if len(policies) > 1:
        lines += _table(
            "Baseline and human policy comparison",
            (
                "Scheduler",
                "Estimator",
                "Fixer",
                "Finished",
                "Attempt success",
                "Limits",
                "Measured",
                "Mean quota used",
            ),
            (
                (s, e, f, n, _rate(ok, n), limits, measured, _usage(mean))
                for s, e, f, n, ok, limits, measured, mean in policies
            ),
        )
    return "\n".join(lines)
