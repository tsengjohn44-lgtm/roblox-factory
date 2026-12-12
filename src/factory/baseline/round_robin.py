"""Round-robin reference scheduler, in configured route order."""

from collections.abc import Sequence
from datetime import datetime

from ..config import Config
from ..interfaces import Estimator
from ..models import AgentState, Assignment, Job, JobState, JobType


class RoundRobinScheduler:
    def __init__(self, config: Config):
        self.config = config
        self._next: dict[JobType, int] = {}

    def assign(
        self,
        jobs: Sequence[Job],
        agents: Sequence[AgentState],
        estimator: Estimator,
        now: datetime,
        capacity: int,
    ) -> list[Assignment]:
        """Walk the queue once, rotating each route only after a successful assignment."""
        available = {a.spec.name: a for a in agents if a.idle}
        limit = min(capacity, self.config.max_parallel_jobs)
        assignments: list[Assignment] = []
        assigned: set[tuple[str, int]] = set()
        for job in jobs:
            if len(assignments) >= limit or not available:
                break
            key = (job.game, job.issue)
            if job.state not in (JobState.QUEUED, JobState.REQUEUED) or key in assigned:
                continue
            route = self.config.routing[job.job_type]
            start = self._next.get(job.job_type, 0)
            for offset in range(len(route.agents)):
                index = (start + offset) % len(route.agents)
                name = route.agents[index]
                agent = available.get(name)
                if agent is None or (job.job_type == JobType.REVIEW and name == job.pr_author):
                    continue
                if agent.probe_required and route.tier != "cheap":
                    continue
                if estimator.remaining(agent, now) <= 0:
                    continue
                assignments.append(Assignment(job, name, route.tier))
                self._next[job.job_type] = (index + 1) % len(route.agents)
                assigned.add(key)
                del available[name]
                break
        return assignments
