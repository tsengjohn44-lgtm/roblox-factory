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
    """Keep per-agent usage history and estimate the cost of future work."""

    def observe(self, sample: CostSample) -> None:
        """Incorporate a finished attempt's measured or duration-based cost."""
        ...

    def remaining(self, agent: AgentState, now: datetime) -> float:
        """Return remaining five-hour quota in percentage points at the supplied time."""
        ...

    def cost(self, agent: str, job_type: JobType) -> float:
        """Predict usage in percentage points for this agent and job type."""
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
        """Select up to capacity jobs, at most one per idle agent. Empty means wait."""
        ...


class Fixer(Protocol):
    """Decide what happens after a check failure, review request or quota limit."""

    def decide(self, event: FixEvent, agents: Sequence[AgentState]) -> FixDecision:
        """Return a retry with context, a requeue or an escalation without side effects."""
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
