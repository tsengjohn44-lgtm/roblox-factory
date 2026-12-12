"""Scheduling requirements in section 6.4, independent of the custom estimator."""

import logging
from datetime import timedelta
from unittest.mock import Mock

import pytest

from factory.brain.scheduler import HumanScheduler
from factory.config import Route
from factory.interfaces import Estimator
from factory.models import Assignment, JobType, QuotaReading


@pytest.fixture
def estimator():
    estimates = Mock(spec=Estimator)
    estimates.remaining.return_value = 80
    estimates.cost.return_value = 10
    return estimates


@pytest.mark.human
def test_use_only_the_configured_route_and_tier(factory_config, job, agent, estimator, now):
    factory_config.routing[JobType.FEATURE] = Route(agents=["agy"], tier="strong")
    scheduler = HumanScheduler(factory_config)
    task = job()
    assert scheduler.assign([task], [agent("codex")], estimator, now, 1) == []
    choices = [agent("codex"), agent("agy")]
    assert scheduler.assign([task], choices, estimator, now, 1) == [
        Assignment(task, "agy", "strong")
    ]


@pytest.mark.human
def test_review_never_goes_to_pr_author(factory_config, job, agent, estimator, now):
    scheduler = HumanScheduler(factory_config)
    review = job(JobType.REVIEW, pr_author="codex")
    assert scheduler.assign([review], [agent("codex")], estimator, now, 1) == []
    choices = [agent("codex"), agent("claude")]
    assert scheduler.assign([review], choices, estimator, now, 1) == [
        Assignment(review, "claude", "strong")
    ]


@pytest.mark.human
@pytest.mark.parametrize(("remaining", "allowed"), [(19.99, False), (20, True)])
def test_safety_margin_boundary(factory_config, job, agent, estimator, now, remaining, allowed):
    factory_config.safety_margin = 2
    estimator.remaining.return_value = remaining
    task = job()
    decisions = HumanScheduler(factory_config).assign([task], [agent("codex")], estimator, now, 1)
    assert decisions == ([Assignment(task, "codex", "standard")] if allowed else [])


@pytest.mark.human
@pytest.mark.parametrize(
    ("claude_used", "codex_used", "codex_days", "expected"),
    [(70, 20, 5, "codex"), (20, 70, 5, "claude"), (50, 50, 1, "codex"), (50, 50, 6, "claude")],
)
def test_prefer_less_weekly_pressure(
    factory_config, job, agent, estimator, now, claude_used, codex_used, codex_days, expected
):
    def candidate(name, used, days):
        reading = QuotaReading(
            name, 20, used, None, now + timedelta(days=days), now, "fixture", 1.0
        )
        return agent(name, reading=reading)

    choices = [candidate("claude", claude_used, 5), candidate("codex", codex_used, codex_days)]
    task = job()
    assert HumanScheduler(factory_config).assign([task], choices, estimator, now, 1) == [
        Assignment(task, expected, "standard")
    ]


@pytest.mark.human
def test_priority_then_oldest_with_one_slot(factory_config, job, agent, estimator, now):
    optional = job(issue=1, created_at=now - timedelta(days=3), labels=frozenset({"nice-to-have"}))
    recent = job(issue=2, labels=frozenset({"must-fix"}))
    urgent = job(issue=3, created_at=now - timedelta(days=1), labels=frozenset({"must-fix"}))
    decisions = HumanScheduler(factory_config).assign(
        [optional, recent, urgent], [agent("codex"), agent("claude")], estimator, now, 1
    )
    assert [a.job for a in decisions] == [urgent]


@pytest.mark.human
def test_never_double_book_or_use_busy_agents(factory_config, job, agent, estimator, now):
    scheduler = HumanScheduler(factory_config)
    tasks = [job(issue=1), job(issue=2)]
    agents = [agent("claude", idle=False), agent("codex")]
    assert scheduler.assign(tasks, agents, estimator, now, 0) == []
    decisions = scheduler.assign(tasks, agents, estimator, now, 2)
    assert [a.agent for a in decisions] == ["codex"]


@pytest.mark.human
def test_after_backoff_only_one_cheap_probe(factory_config, job, agent, estimator, now):
    scheduler = HumanScheduler(factory_config)
    probing = agent("codex", limited_until=now, probe_required=True)
    tasks = [job(), job(JobType.TEST, 2), job(JobType.FIX, 3)]
    decisions = scheduler.assign(tasks, [probing], estimator, now, 2)
    assert len(decisions) == 1
    assert decisions[0].job in tasks[1:]
    assert decisions[0].model_tier == "cheap"


@pytest.mark.human
def test_exhaustion_logs_earliest_reset(factory_config, job, agent, estimator, now, caplog):
    estimator.remaining.return_value = 0
    earliest = now + timedelta(minutes=5)
    agents = [
        agent("claude", limited_until=now + timedelta(hours=1)),
        agent("codex", limited_until=earliest),
    ]
    with caplog.at_level(logging.INFO):
        assert HumanScheduler(factory_config).assign([job()], agents, estimator, now, 1) == []
    timestamps = (earliest.isoformat(), earliest.isoformat().replace("+00:00", "Z"), str(earliest))
    assert any(stamp in caplog.text for stamp in timestamps) or any(
        getattr(record, "next_reset", None) in (earliest, *timestamps) for record in caplog.records
    )
