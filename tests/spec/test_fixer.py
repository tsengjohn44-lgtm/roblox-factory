"""Fix decisions in section 6.5. The coordinator applies their external effects."""

from dataclasses import replace

import pytest

from factory.brain.fixer import HumanFixer
from factory.config import Route
from factory.models import FixEvent, JobType


@pytest.fixture
def failure(job):
    return FixEvent(
        job(pr_number=21, pr_author="codex"),
        "codex",
        "check_failed",
        ("src/game.py",),
        0,
        ("first check failed",),
    )


@pytest.fixture
def roster(agent):
    return [agent("codex"), agent("claude"), agent("agy")]


@pytest.mark.human
@pytest.mark.parametrize(
    ("trigger", "detail"),
    [
        ("check_failed", "failing test output"),
        ("changes_requested", "reviewer requested a regression test"),
    ],
)
def test_first_retry_returns_to_author_with_evidence(
    factory_config, failure, roster, trigger, detail
):
    event = replace(failure, trigger=trigger, logs=(detail,))
    result = HumanFixer(factory_config).decide(event, roster)
    assert result.action == "retry"
    assert result.agent == event.author
    assert result.context == (detail,)


@pytest.mark.human
def test_second_retry_switches_to_eligible_agent_with_both_logs(factory_config, failure, roster):
    factory_config.routing[JobType.FIX] = Route(tier="cheap", agents=["codex", "agy"])
    event = replace(failure, completed_fixes=1, logs=(*failure.logs, "first retry failed"))
    result = HumanFixer(factory_config).decide(event, roster)
    assert result.action == "retry"
    assert result.agent == "agy"
    assert result.context == event.logs


@pytest.mark.human
@pytest.mark.parametrize("maximum", [0, 1, 2])
def test_configured_retry_cap_requests_one_escalation(factory_config, failure, roster, maximum):
    factory_config.max_fix_attempts = maximum
    evidence = ("initial failure", "author retry failed", "second agent failed")
    event = replace(failure, completed_fixes=maximum, logs=evidence[: maximum + 1])
    result = HumanFixer(factory_config).decide(event, roster)
    # One escalation instructs the caller to apply needs-jonathan and post one summary.
    assert result.action == "escalate"
    assert result.agent is None
    assert result.reason.strip()


@pytest.mark.human
def test_limit_does_not_spend_a_retry(factory_config, failure, roster):
    fixer = HumanFixer(factory_config)
    interrupted = replace(failure, trigger="limit", completed_fixes=1)
    result = fixer.decide(interrupted, roster)
    assert result.action == "requeue" and result.agent is None
    resumed = replace(interrupted, trigger="check_failed", logs=("initial", "first retry"))
    retry = fixer.decide(resumed, roster)
    assert retry.action == "retry" and retry.agent in {"claude", "agy"}
    assert retry.context == resumed.logs


@pytest.mark.human
@pytest.mark.parametrize("trigger", ["check_failed", "changes_requested", "limit"])
def test_protected_files_always_escalate(factory_config, failure, roster, trigger):
    event = replace(
        failure, trigger=trigger, changed_paths=("src/game.py", ".github/workflows/ci.yml")
    )
    result = HumanFixer(factory_config).decide(event, roster)
    assert result.action == "escalate"
    assert result.agent is None
    assert result.reason.strip()
