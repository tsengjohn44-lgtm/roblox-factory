from dataclasses import replace
from itertools import product

import pytest

from factory.baseline.gauge_only import GaugeOnlyEstimator
from factory.baseline.round_robin import RoundRobinScheduler
from factory.baseline.simple_fixer import SimpleFixer
from factory.brain.estimator import HumanEstimator
from factory.brain.fixer import HumanFixer
from factory.brain.scheduler import HumanScheduler
from factory.models import BrainVersions
from factory.policies import build_policies
from factory.store import Store


@pytest.mark.parametrize(
    ("scheduler", "estimator", "fixer"), list(product(("baseline", "human"), repeat=3))
)
def test_choices_are_independent(factory_config, scheduler, estimator, fixer):
    versions = BrainVersions(scheduler, estimator, fixer)
    factory_config.brain = versions
    policies = build_policies(factory_config)
    assert type(policies.scheduler) is (
        HumanScheduler if scheduler == "human" else RoundRobinScheduler
    )
    assert type(policies.estimator) is (
        HumanEstimator if estimator == "human" else GaugeOnlyEstimator
    )
    assert type(policies.fixer) is (HumanFixer if fixer == "human" else SimpleFixer)
    assert policies.versions == versions


def test_attempt_preserves_the_selected_versions(factory_config, task):
    assignment, attempt = task()
    factory_config.brain = BrainVersions(fixer="human")
    policies = build_policies(factory_config)
    factory_config.brain = BrainVersions()
    with Store(":memory:") as store:
        store.save_job(assignment.job)
        store.save_attempt(replace(attempt, brain=policies.versions))
        assert store.get_attempt(attempt.id).brain == BrainVersions(fixer="human")
