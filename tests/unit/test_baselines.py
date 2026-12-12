"""Reference policies intentionally stay independent of the custom behavior specs."""

from dataclasses import replace
from datetime import timedelta

import pytest

from factory.baseline.gauge_only import GaugeOnlyEstimator
from factory.baseline.round_robin import RoundRobinScheduler
from factory.baseline.simple_fixer import SimpleFixer
from factory.config import Route
from factory.models import Assignment, CostSample, FixEvent, JobState, JobType, QuotaReading


@pytest.mark.parametrize(("used", "expected"), [(None, 50), (0, 100), (100, 0), (22.5, 77.5)])
def test_gauge_uses_only_five_hour_reading(agent, now, used, expected):
    reading = QuotaReading("codex", used, 91, None, None, now - timedelta(hours=1), "fixture", 0.1)
    gauge = GaugeOnlyEstimator()
    state = agent("codex", reading=reading)
    assert gauge.remaining(state, now) == expected
    assert gauge.remaining(agent("codex"), now) == 50


def test_gauge_honors_active_limit_until_deadline(agent, now):
    gauge = GaugeOnlyEstimator()
    deadline = now + timedelta(minutes=5)
    state = agent("claude", limited_until=deadline)
    assert gauge.remaining(state, now) == 0
    assert gauge.remaining(state, deadline) == 50


def test_gauge_never_learns_costs(agent, now):
    gauge = GaugeOnlyEstimator()
    gauge.observe(CostSample("codex", JobType.FIX, 12, now, "gauge"))
    assert gauge.cost("codex", JobType.FIX) == gauge.cost("agy", JobType.TEST) == 1.0
    assert gauge.remaining(agent("codex"), now) == 50


def test_round_robin_rotates_per_route_across_polls(factory_config, agent, job, now):
    scheduler = RoundRobinScheduler(factory_config)
    agents = [agent("codex"), agent("claude")]
    gauge = GaugeOnlyEstimator()
    feature = job()
    test = job(JobType.TEST, 2)
    for task, expected, tier in [
        (feature, "claude", "standard"),
        (test, "codex", "cheap"),
        (feature, "codex", "standard"),
        (feature, "claude", "standard"),
        (test, "claude", "cheap"),
    ]:
        assert scheduler.assign([task], agents, gauge, now, 1) == [Assignment(task, expected, tier)]


def test_round_robin_follows_custom_eligibility_and_review_exclusion(
    factory_config, agent, job, now
):
    factory_config.routing[JobType.REVIEW] = Route(tier="cheap", agents=["agy", "claude"])
    scheduler = RoundRobinScheduler(factory_config)
    review = job(JobType.REVIEW, pr_author="agy")
    states = [agent("codex"), agent("agy"), agent("claude", idle=False)]
    assert scheduler.assign([review], states, GaugeOnlyEstimator(), now, 1) == []
    states[-1] = agent("claude")
    assert scheduler.assign([review], states, GaugeOnlyEstimator(), now, 1) == [
        Assignment(review, "claude", "cheap")
    ]


@pytest.mark.parametrize(("capacity", "count"), [(0, 0), (1, 1), (3, 2)])
def test_round_robin_caps_slots_and_avoids_duplicate_issues(
    factory_config, agent, job, now, capacity, count
):
    scheduler = RoundRobinScheduler(factory_config)
    agents = [agent(name) for name in factory_config.agents]
    first = job(JobType.FIX)
    second = replace(first, game="other", state=JobState.REQUEUED)
    jobs = [job(issue=9, state=JobState.RUNNING), first, first, second, job(JobType.FIX, 3)]
    assignments = scheduler.assign(jobs, agents, GaugeOnlyEstimator(), now, capacity)
    assert [a.job for a in assignments] == [first, second][:count]
    assert len({a.agent for a in assignments}) == count


def test_round_robin_can_skip_blocked_jobs_and_agents(factory_config, agent, job, now):
    agents = [
        agent("claude", limited_until=now + timedelta(minutes=5)),
        agent("codex", reading=QuotaReading("codex", 100, None, None, None, now, "fixture", 1)),
        agent("agy", probe_required=True),
    ]
    scheduler = RoundRobinScheduler(factory_config)
    fix = job(JobType.FIX, 3)
    jobs = [job(), job(JobType.POLISH, 2), fix, job(JobType.FIX, 4)]
    assert scheduler.assign(jobs, agents, GaugeOnlyEstimator(), now, 2) == [
        Assignment(fix, "agy", "cheap")
    ]


@pytest.fixture
def failure(job):
    return FixEvent(job(), "codex", "check_failed", ("src/game.py",), 0, ("failure token=private",))


@pytest.mark.parametrize("trigger", ["check_failed", "changes_requested"])
def test_simple_fixer_retries_once_with_author(factory_config, failure, agent, trigger):
    fixer = SimpleFixer(factory_config)
    agents = [agent("claude"), agent("codex")]
    event = replace(failure, trigger=trigger)
    decision = fixer.decide(event, agents)
    assert decision.action == "retry" and decision.agent == "codex"
    assert decision.context == ("failure [REDACTED]",)
    assert fixer.decide(replace(event, completed_fixes=1), agents).action == "escalate"


def test_simple_fixer_requeues_limits_and_guards_protected_files(factory_config, failure, agent):
    fixer = SimpleFixer(factory_config)
    event = replace(failure, trigger="limit", completed_fixes=1)
    decision = fixer.decide(event, [agent("codex")])
    assert decision.action == "requeue" and decision.agent is None
    for trigger in ("check_failed", "changes_requested", "limit"):
        protected = replace(failure, trigger=trigger, changed_paths=(".github/workflows/ci.yml",))
        assert fixer.decide(protected, [agent("codex")]).action == "escalate"


def test_simple_fixer_does_not_substitute_or_bypass_disabled_retries(
    factory_config, failure, agent
):
    assert SimpleFixer(factory_config).decide(failure, [agent("claude")]).action == "escalate"
    factory_config.max_fix_attempts = 0
    assert SimpleFixer(factory_config).decide(failure, [agent("codex")]).action == "escalate"


def test_simple_fixer_respects_custom_fix_route(factory_config, failure, agent):
    factory_config.routing[JobType.FIX] = Route(tier="cheap", agents=["claude"])
    result = SimpleFixer(factory_config).decide(failure, [agent("codex"), agent("claude")])
    assert result.action == "escalate" and result.agent is None
