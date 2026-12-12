# HUMAN-OWNED: Jonathan implements this. Codex: do not implement.
"""Custom estimator contract. See CODEX_BUILD.md section 6.3."""

from dataclasses import dataclass
from datetime import datetime

from ..config import Config
from ..models import AgentState, CostSample, JobType


@dataclass
class HumanEstimator:
    config: Config

    def observe(self, sample: CostSample) -> None:
        """Record one finished attempt's cost sample."""
        raise NotImplementedError

    def remaining(self, agent: AgentState, now: datetime) -> float:
        """Return the agent's estimated remaining five-hour quota in percentage points."""
        raise NotImplementedError

    def cost(self, agent: str, job_type: JobType) -> float:
        """Return the estimated cost of the next attempt for this agent and job type."""
        raise NotImplementedError
