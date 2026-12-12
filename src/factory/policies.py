"""Construct the configured policy instances once and retain their metric labels."""

from dataclasses import dataclass

from .baseline.gauge_only import GaugeOnlyEstimator
from .baseline.round_robin import RoundRobinScheduler
from .baseline.simple_fixer import SimpleFixer
from .brain.estimator import HumanEstimator
from .brain.fixer import HumanFixer
from .brain.scheduler import HumanScheduler
from .config import Config
from .interfaces import Estimator, Fixer, Scheduler
from .models import BrainVersions


@dataclass(frozen=True)
class Policies:
    scheduler: Scheduler
    estimator: Estimator
    fixer: Fixer
    versions: BrainVersions


def build_policies(config: Config) -> Policies:
    """Select each implementation independently. Never silently substitute a baseline."""
    versions = config.brain
    return Policies(
        scheduler=RoundRobinScheduler(config)
        if versions.scheduler == "baseline"
        else HumanScheduler(config),
        estimator=GaugeOnlyEstimator()
        if versions.estimator == "baseline"
        else HumanEstimator(config),
        fixer=SimpleFixer(config) if versions.fixer == "baseline" else HumanFixer(config),
        versions=versions,
    )
