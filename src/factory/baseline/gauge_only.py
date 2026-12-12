"""Reference estimator using the latest five-hour gauge without learning."""

from datetime import datetime

from ..models import AgentState, CostSample, JobType


class GaugeOnlyEstimator:
    def observe(self, sample: CostSample) -> None:
        """Ignore cost samples so the reference estimate stays constant."""

    def remaining(self, agent: AgentState, now: datetime) -> float:
        """Honor an active limit, then use the gauge or assume half the quota remains."""
        if agent.limited_until is not None and now < agent.limited_until:
            return 0.0
        reading = agent.reading
        if reading is None or reading.used_pct_5h is None:
            return 50.0
        return 100.0 - reading.used_pct_5h

    def cost(self, agent: str, job_type: JobType) -> float:
        """Use one nominal percentage point for every job, including unseen job types."""
        return 1.0
