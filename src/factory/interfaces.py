"""Contracts for the coordinator. Policy implementations are selected separately."""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .models import (
    AgentState,
    Assignment,
    Attempt,
    CheckResult,
    CostSample,
    FixDecision,
    FixEvent,
    Job,
    JobType,
    QuotaReading,
)


class Estimator(Protocol):
    """Estimate quota and costs in percentage points for one coordinator.

    Callers reuse the instance across polls and pass timezone-aware times.
    An estimator can keep observation history, but never reads the sensors itself.
    """

    def observe(self, sample: CostSample) -> None:
        """Receive one measured or duration-based cost per finished attempt.

        Learning implementations keep independent histories for each agent
        and job type. A fixed-cost implementation may ignore the sample.
        """
        ...

    def remaining(self, agent: AgentState, now: datetime) -> float:
        """Return five-hour quota remaining at now, between 0 and 100.

        Use the supplied snapshot, including its optional reading. An active
        limited_until deadline overrides every gauge and estimate. Repeated
        queries must not charge a completed job more than once.
        """
        ...

    def cost(self, agent: str, job_type: JobType) -> float:
        """Predict the nonnegative five-hour cost of one attempt of this job type."""
        ...


class Scheduler(Protocol):
    """Choose assignments using configured routing, capacity and estimated quota."""

    def assign(
        self,
        jobs: Sequence[Job],
        agents: Sequence[AgentState],
        estimator: Estimator,
        now: datetime,
        capacity: int,
    ) -> list[Assignment]:
        """Assign queued or requeued jobs using the configured agents and model tiers.

        capacity is the number of free slots for this poll. Return at most
        one assignment per issue and per idle agent. Exclude the PR author
        from reviews. An agent awaiting a probe can only take a cheap job
        after its backoff expires. An empty list means wait.
        """
        ...


class Fixer(Protocol):
    """Decide what happens after a check failure, review request or quota limit."""

    def decide(self, event: FixEvent, agents: Sequence[AgentState]) -> FixDecision:
        """Return one decision for the event and current agent roster.

        Retry decisions include the agent and ordered failure or review
        context. Quota interruptions requeue without spending an attempt.
        A change under .github/ always escalates. The caller applies the
        decision, including any labels and comments, exactly once.
        """
        ...


class QuotaSensor(Protocol):
    """Read a single subscription's gauge without interrupting the daemon."""

    def read(self) -> QuotaReading | None:
        """Return the latest reading or None. Log malformed input and never raise."""
        ...


class AgentRunner(Protocol):
    """Manage one asynchronous agent execution in its dedicated checkout."""

    def start(self, assignment: Assignment, attempt: Attempt, worktree: Path, prompt: str) -> None:
        """Launch a job in the supplied worktree and return without waiting for exit."""
        ...

    def poll(self, attempt_id: str) -> Attempt | None:
        """Return a completed attempt or None while its process is still running."""
        ...

    def stop(self, attempt_id: str) -> None:
        """Terminate only the execution belonging to this attempt."""
        ...


class PlatformAdapter(Protocol):
    """Provide platform-specific files and checks to a platform-neutral coordinator."""

    name: str

    def template_dir(self) -> Path:
        """Locate the project template for a new game."""
        ...

    def local_checks(self, repo: Path) -> list[CheckResult]:
        """Run pre-push checks in the given repository and return individual results."""
        ...

    def required_ci_checks(self) -> list[str]:
        """List remote check names whose failures require a response."""
        ...

    def setup_instructions(self, game: str) -> str:
        """Describe one-time manual setup for this game without performing it."""
        ...
