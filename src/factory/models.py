"""Immutable records shared by the coordinator, policies and storage."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

type Tier = Literal["cheap", "standard", "strong"]
type Implementation = Literal["baseline", "human"]
type Outcome = Literal["success", "failure", "limit", "timeout", "cancelled"]


class JobType(StrEnum):
    PLAN = "plan"
    FEATURE = "feature"
    FIX = "fix"
    REVIEW = "review"
    POLISH = "polish"
    TEST = "test"


class JobState(StrEnum):
    QUEUED = "queued"
    ASSIGNED = "assigned"
    RUNNING = "running"
    PR_OPEN = "pr_open"
    CHECKING = "checking"
    REVIEWING = "reviewing"
    MERGED = "merged"
    REQUEUED = "requeued"
    FIXING = "fixing"
    ESCALATED = "escalated"


@dataclass(frozen=True)
class Job:
    """Issue numbers are local to a game repository."""

    game: str
    issue: int
    job_type: JobType
    created_at: datetime
    title: str = ""
    body: str = ""
    state: JobState = JobState.QUEUED
    labels: frozenset[str] = frozenset()
    assigned_agent: str | None = None
    pr_number: int | None = None
    pr_author: str | None = None
    merged_at: datetime | None = None
    head_sha: str | None = None
    pending_sha: str | None = None
    fix_logs: tuple[str, ...] = ()  # One trigger per completed automatic fix.
    escalation_reason: str | None = None
    pr_created_at: datetime | None = None


@dataclass(frozen=True)
class BrainVersions:
    scheduler: Implementation = "baseline"
    estimator: Implementation = "baseline"
    fixer: Implementation = "baseline"


@dataclass(frozen=True)
class Attempt:
    """One execution, with a stable ID across start and completion events."""

    id: str
    game: str
    issue: int
    agent: str
    model_tier: Tier
    job_type: JobType
    started_at: datetime
    brain: BrainVersions
    quota_before: float | None = None  # Five-hour usage percentages, not remaining.
    quota_after: float | None = None
    ended_at: datetime | None = None
    outcome: Outcome | None = None


@dataclass(frozen=True)
class AgentSpec:
    name: str
    cmd: tuple[str, ...]
    tiers: dict[Tier, str]
    limit_patterns: tuple[str, ...]
    monthly_cost: float


@dataclass(frozen=True)
class QuotaReading:
    agent: str
    used_pct_5h: float | None
    used_pct_week: float | None
    resets_at_5h: datetime | None
    resets_at_week: datetime | None
    observed_at: datetime
    source: str
    trust: float

    def __post_init__(self) -> None:
        for pct in (self.used_pct_5h, self.used_pct_week):
            if pct is not None and not 0 <= pct <= 100:
                raise ValueError("quota usage must be a percentage")
        if not 0 <= self.trust <= 1:
            raise ValueError("trust must be between zero and one")


@dataclass(frozen=True)
class CostSample:
    agent: str
    job_type: JobType
    cost_pct: float
    observed_at: datetime
    source: Literal["gauge", "duration"]


@dataclass(frozen=True)
class AgentState:
    """Latest snapshot supplied by the coordinator.

    limited_until is the provider reset or the end of the configured backoff
    when no reset is known. In the latter case probe_required stays true
    until a cheap probe succeeds. All times are timezone-aware.
    """

    spec: AgentSpec
    idle: bool
    reading: QuotaReading | None
    limited_until: datetime | None = None
    probe_required: bool = False


@dataclass(frozen=True)
class Assignment:
    job: Job
    agent: str
    model_tier: Tier


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    details: str = ""


@dataclass(frozen=True)
class FixEvent:
    """One failure with its PR author, old and new changed paths and ordered evidence.

    completed_fixes counts finished retries, excluding quota interruptions.
    logs contains failure output or review comments, oldest first.
    """

    job: Job
    author: str
    trigger: Literal["check_failed", "changes_requested", "limit"]
    changed_paths: tuple[str, ...]
    completed_fixes: int
    logs: tuple[str, ...]


@dataclass(frozen=True)
class FixDecision:
    """Instructions for the coordinator, without side effects.

    retry names the requested agent and supplies prompt context. requeue
    preserves the retry count. escalate stops retries and instructs the
    coordinator to apply needs-jonathan and post the reason once.
    """

    action: Literal["retry", "requeue", "escalate"]
    reason: str
    agent: str | None = None
    context: tuple[str, ...] = ()
