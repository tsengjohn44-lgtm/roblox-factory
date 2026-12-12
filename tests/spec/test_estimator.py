"""Behavior required from Jonathan's cost estimator and quota fusion (section 6.3)."""

from dataclasses import replace
from datetime import timedelta

import pytest

from factory.brain.estimator import HumanEstimator
from factory.models import CostSample, JobType, QuotaReading


def gauge(at, used, *, trust=1.0, reset=None):
    return QuotaReading("codex", used, None, reset, None, at, "fixture", trust)


@pytest.mark.human
def test_no_readings_still_produce_a_bounded_estimate(factory_config, agent, now):
    estimator = HumanEstimator(factory_config)
    state = agent("codex")
    remaining = estimator.remaining(state, now)
    assert 0 <= remaining <= 100
    assert estimator.remaining(state, now) == remaining


@pytest.mark.human
def test_fresh_trusted_gauge(factory_config, agent, now):
    estimator = HumanEstimator(factory_config)
    state = agent("codex", reading=gauge(now, 17.5))
    assert estimator.remaining(state, now) == pytest.approx(82.5)


@pytest.mark.human
@pytest.mark.parametrize(("alpha", "expected"), [(0.3, 13), (0.5, 15)])
def test_cost_history_is_per_agent_and_job_type(factory_config, now, alpha, expected):
    factory_config.alpha = alpha
    estimator = HumanEstimator(factory_config)
    estimator.observe(CostSample("codex", JobType.FIX, 10, now, "gauge"))
    estimator.observe(CostSample("claude", JobType.FIX, 6, now, "gauge"))
    estimator.observe(CostSample("codex", JobType.TEST, 3, now, "duration"))
    estimator.observe(CostSample("codex", JobType.FIX, 20, now + timedelta(minutes=1), "duration"))
    assert estimator.cost("codex", JobType.FIX) == pytest.approx(expected)
    assert estimator.cost("claude", JobType.FIX) == pytest.approx(6)
    assert estimator.cost("codex", JobType.TEST) == pytest.approx(3)


@pytest.mark.human
def test_stale_gauge_loses_weight_and_spending_is_counted_once(factory_config, agent, now):
    factory_config.stale_after_minutes = 20
    estimator = HumanEstimator(factory_config)
    state = agent("codex", reading=gauge(now, 20))
    assert estimator.remaining(state, now) == pytest.approx(80)
    estimator.observe(CostSample("codex", JobType.FIX, 10, now + timedelta(minutes=1), "gauge"))
    assert 70 < estimator.remaining(state, now + timedelta(minutes=10)) < 80
    stale = now + timedelta(minutes=21)
    assert estimator.remaining(state, stale) == pytest.approx(70)
    assert estimator.remaining(state, stale) == pytest.approx(70)


@pytest.mark.human
def test_conflicting_fresh_gauge_and_estimate(factory_config, agent, now):
    estimator = HumanEstimator(factory_config)
    initial = agent("codex", reading=gauge(now, 20))
    assert estimator.remaining(initial, now) == pytest.approx(80)
    estimator.observe(CostSample("codex", JobType.FIX, 10, now + timedelta(minutes=1), "gauge"))
    later = now + timedelta(minutes=2)
    # The new gauge reports 20 remaining with 60% trust. The prior estimate is 70.
    snapshot = replace(initial, reading=gauge(later, 80, trust=0.6))
    assert estimator.remaining(snapshot, later) == pytest.approx(40)


@pytest.mark.human
def test_limit_overrides_gauge_until_provider_reset(factory_config, agent, now):
    estimator = HumanEstimator(factory_config)
    reset = now + timedelta(minutes=10)
    state = agent("codex", reading=gauge(now, 5, reset=reset), limited_until=reset)
    assert estimator.remaining(state, now) == 0
    assert estimator.remaining(state, reset - timedelta(seconds=1)) == 0
    refreshed = replace(state, reading=gauge(reset, 2))
    assert estimator.remaining(refreshed, reset) == pytest.approx(98)


@pytest.mark.human
def test_unknown_reset_blocks_until_backoff_expires(factory_config, agent, now):
    estimator = HumanEstimator(factory_config)
    deadline = now + timedelta(minutes=factory_config.default_backoff_minutes)
    state = agent("codex", limited_until=deadline, probe_required=True)
    assert estimator.remaining(state, deadline - timedelta(seconds=1)) == 0
    assert estimator.remaining(state, deadline) > 0
