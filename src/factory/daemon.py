"""Foreground coordinator. Only the policy objects make scheduling and retry decisions."""

import fcntl
import json
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .config import Config
from .github import GitHubClient, GitHubError, Issue, MergeBlocked
from .interfaces import AgentRunner, PlatformAdapter, QuotaSensor
from .models import AgentState, Assignment, Attempt, CostSample, FixEvent, Job, JobState, JobType
from .policies import build_policies
from .pulls import inspect_pull
from .queue import IssueQueue, approved, mirror
from .redaction import redact
from .runners.base import cancel_workers
from .runners.prompts import render_prompt
from .store import Store
from .worktrees import checkout, completed_head

_LOCAL_ERRORS = (OSError, subprocess.SubprocessError, ValueError, RuntimeError)


def utc_now() -> datetime:
    return datetime.now(UTC)


def cost_sample(attempt: Attempt) -> CostSample:
    before, after = attempt.quota_before, attempt.quota_after
    if before is not None and after is not None and after >= before:
        return CostSample(
            attempt.agent, attempt.job_type, after - before, attempt.ended_at, "gauge"
        )
    duration = attempt.ended_at - attempt.started_at
    percent = min(100.0, 100 * duration / timedelta(hours=5))
    return CostSample(attempt.agent, attempt.job_type, percent, attempt.ended_at, "duration")


def roster(config: Config, store: Store, now: datetime) -> list[AgentState]:
    busy = {a.agent for a in store.unfinished()}
    states = []
    for name in config.agents:
        state = store.agent_state(config.agent_spec(name), idle=name not in busy)
        reading = state.reading
        if reading and (
            (reading.resets_at_5h and reading.resets_at_5h <= now)
            or (state.limited_until and reading.observed_at <= state.limited_until <= now)
        ):
            state = replace(state, reading=replace(reading, used_pct_5h=None))
        states.append(state)
    return states


@dataclass(frozen=True)
class Retry:
    event: FixEvent
    agent: str
    context: tuple[str, ...]


@dataclass(frozen=True)
class Running:
    attempt: Attempt
    path: Path
    before: str
    retry: Retry | None


class Daemon:
    def __init__(
        self,
        config: Config,
        store: Store,
        github: GitHubClient,
        repo: Path,
        runners: Mapping[str, AgentRunner],
        sensors: Sequence[QuotaSensor],
        *,
        home: Path | None = None,
        base: str = "main",
        required_checks: Sequence[str] = (),
        adapter: PlatformAdapter | None = None,
        clock: Callable[[], datetime] = utc_now,
    ):
        self.config = config
        self.store = store
        self.github = github
        self.queue = IssueQueue(store, github, repo, base)
        self.runners = runners
        self.sensors = sensors
        self.policies = build_policies(config)
        self.home = home or Path.home() / ".factory"
        self.adapter = adapter
        self.required = frozenset(required_checks).union(
            adapter.required_ci_checks() if adapter else ()
        )
        self.clock = clock
        self.active: dict[int, Running] = {}
        self.started = False
        self.log_path = self.home / "logs/daemon.jsonl"
        self.log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def log(self, decision: str, issue: int | None = None, **details) -> None:
        record = dict(
            at=self.clock().isoformat(),
            game=self.github.repo,
            issue=issue,
            decision=decision,
            **details,
        )
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(
                json.dumps({k: redact(v) if isinstance(v, str) else v for k, v in record.items()})
                + "\n"
            )

    @property
    def paused(self) -> bool:
        return (self.home / "PAUSE").exists() or (self.home / "STOP").exists()

    def run(self) -> None:
        """One coordinator owns the home, including all its detached supervisors."""
        with (self.home / "daemon.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                while not (self.home / "STOP").exists():
                    self.step()
                    deadline = time.monotonic() + self.config.poll_seconds
                    while time.monotonic() < deadline and not (self.home / "STOP").exists():
                        time.sleep(0.25)
            finally:
                self.shutdown()

    def recover(self) -> None:
        """Cancel detached workers before letting the scheduler reuse their checkouts."""
        cancel_workers(self.home)
        for attempt in self.store.unfinished():
            job = self.store.get_job(attempt.game, attempt.issue)
            ended = max(self.clock(), attempt.started_at)
            self.store.save_attempt(
                replace(attempt, ended_at=ended, outcome="cancelled"),
                job=replace(job, state=JobState.REQUEUED, assigned_agent=None),
            )
            self.log("orphan_requeued", job.issue, attempt=attempt.id)
        self.started = True

    def step(self) -> None:
        """Execute one bounded poll. Never schedule from a failed or stale queue fetch."""
        if self.paused:
            return
        if not self.started:
            self.recover()
        try:
            issues = self.queue.snapshot()
        except GitHubError:
            issues = []
            self.log("queue_unavailable")
        try:
            playtests = self.github.list_issues(label="escaped", state="all")
            self.store.save_escaped_issues(
                self.github.repo,
                {i.number: i.created_at for i in playtests if "punch" in i.label_names},
            )
        except GitHubError:
            self.log("playtests_unavailable")
        for sensor in self.sensors:
            if reading := sensor.read():
                self.store.save_reading(reading)
        self.store.record_monthly_cost(self.clock(), self.config.monthly_cost)
        agents = roster(self.config, self.store, self.clock())
        jobs, retries = [], []
        for issue in issues:
            if self.paused:
                return
            try:
                item = self._sync(issue, agents)
            except GitHubError:
                self.log("github_retry", issue.number)
                continue
            if isinstance(item, Retry):
                retries.append(item)
            elif item:
                jobs.append(item)
        self._schedule(jobs, retries, agents)
        if not self.paused:
            self._reap()

    def _sync(self, issue: Issue, agents: list[AgentState]) -> Job | Retry | None:
        previous = self.store.get_job(self.github.repo, issue.number)
        job = mirror(self.github.repo, issue, previous)
        if job.issue in self.active:
            if not approved(issue):
                attempt = self.active[job.issue].attempt
                self.runners[attempt.agent].stop(attempt.id)
            return None
        if job.state == JobState.MERGED or job.escalation_reason:
            if job.escalation_reason:
                self._escalate(job, job.escalation_reason)
            else:
                self.queue.sync(job)
            return None
        if not approved(issue):
            if job.pr_number:
                pr = self.github.get_pull_request(job.pr_number)
                if pr.merged_at:
                    self.queue.merged(job, pr.merged_at)
                    return None
            state = JobState.ESCALATED if "needs-jonathan" in job.labels else JobState.REQUEUED
            self.queue.sync(replace(job, state=state, assigned_agent=None))
            return None
        if job.state == JobState.ESCALATED:
            # Explicitly removing needs-jonathan and re-adding approval releases the hold.
            job = replace(job, state=JobState.REQUEUED)
        if job.state in {JobState.ASSIGNED, JobState.RUNNING, JobState.FIXING} or (
            not previous and "factory:running" in job.labels
        ):
            job = replace(job, state=JobState.REQUEUED, assigned_agent=None)
            self.log("orphan_requeued", job.issue)
        try:
            if job.pending_sha:
                if not self.paused:
                    self.queue.deliver(job)
                    self.log("pr_updated", job.issue)
                return None
            if not job.pr_number:
                job = self.queue.sync(job)
                if job.job_type == JobType.REVIEW:
                    author = self.queue.review_author(job)
                    if not author:
                        self._escalate(job, "Reference one tracked PR so its author is excluded.")
                        return None
                    return replace(job, pr_author=author)
                return job
            result = inspect_pull(
                self.store, self.github, job, self.queue.base, self.required, self.clock()
            )
            if result.merged_at:
                self.queue.merged(job, result.merged_at)
                self.log("merged", job.issue)
                return None
            job = self.queue.sync(replace(job, state=result.state))
            if event := result.failure:
                decision = self.policies.fixer.decide(event, agents)
                self.log("fix_" + decision.action, job.issue, agent=decision.agent)
                if decision.action == "escalate":
                    self._escalate(job, decision.reason)
                elif decision.action == "retry":
                    return Retry(replace(event, job=job), decision.agent, decision.context)
                else:
                    self.queue.sync(replace(job, state=JobState.REQUEUED, assigned_agent=None))
            elif result.ready and approved(self.github.get_issue(job.issue)) and not self.paused:
                self.github.merge_pull_request(
                    job.pr_number, expected_head=job.head_sha, expected_base=self.queue.base
                )
                self.queue.merged(job, self.clock())
                self.log("merged", job.issue)
            else:
                self.log("wait", job.issue, state=result.state)
        except MergeBlocked:
            self._escalate(job, "Protected, incomplete or unexpected PR changes.")
        except (OSError, subprocess.SubprocessError, ValueError):
            self._escalate(job, "Could not safely push the verified branch.")
        return None

    def _escalate(self, job: Job, reason: str) -> None:
        self.log("escalated", job.issue, reason=reason)
        try:
            self.queue.sync(
                replace(job, state=JobState.ESCALATED, escalation_reason=redact(reason))
            )
        except GitHubError:
            self.log("github_retry", job.issue)

    def _schedule(self, jobs: list[Job], retries: list[Retry], agents: list[AgentState]) -> None:
        """Run the fixer's requested author through the same eligibility and capacity checks."""
        free = self.config.max_parallel_jobs - len(self.active)
        if free <= 0 or self.paused:
            return
        available = [a for a in agents if a.idle]
        now = self.clock()
        for retry in retries:
            if free <= 0 or self.paused:
                return
            job = replace(retry.event.job, job_type=JobType.FIX, state=JobState.REQUEUED)
            eligible = [a for a in available if a.spec.name == retry.agent]
            picks = self.policies.scheduler.assign([job], eligible, self.policies.estimator, now, 1)
            if picks:
                self._launch(picks[0], retry)
                available = [a for a in available if a.spec.name != retry.agent]
                free -= 1
        if jobs and free > 0:
            picks = self.policies.scheduler.assign(
                jobs, available, self.policies.estimator, now, free
            )
            if not picks:
                self.log("no_assignment")
            for pick in picks:
                if self.paused:
                    break
                self._launch(pick, None)

    def _launch(self, assignment: Assignment, retry: Retry | None) -> None:
        # The scheduler sees the reviewed PR's author. This issue's eventual PR has its own.
        job = retry.event.job if retry else replace(assignment.job, pr_author=None)
        agent = assignment.agent
        if (
            len(self.active) >= self.config.max_parallel_jobs
            or job.issue in self.active
            or any(run.attempt.agent == agent for run in self.active.values())
        ):
            return
        try:
            path, before = checkout(self.queue.repo, job, self.queue.base)
            context = "\n\n".join(retry.context) if retry else ""
            review = retry and retry.event.trigger == "changes_requested"
            prompt = render_prompt(
                assignment.job,
                path,
                failure_log="" if review else context,
                review_comments=context if review else "",
            )
            current = self.github.get_issue(job.issue)
            if not approved(current) or self.paused or current.label_names != job.labels:
                return
            job = self.queue.sync(replace(job, state=JobState.ASSIGNED, assigned_agent=agent))
        except GitHubError:
            self.log("github_retry", job.issue)
            return
        except _LOCAL_ERRORS:
            self._escalate(job, "Could not safely prepare the job checkout.")
            return
        if self.paused or "agent-ready" not in job.labels or "needs-jonathan" in job.labels:
            return
        reading = self.store.latest_reading(agent)
        attempt = Attempt(
            uuid4().hex,
            job.game,
            job.issue,
            agent,
            assignment.model_tier,
            assignment.job.job_type,
            self.clock(),
            self.policies.versions,
            reading.used_pct_5h if reading else None,
        )
        job = replace(job, state=JobState.FIXING if retry else JobState.RUNNING)
        self.store.save_attempt(attempt, job=job)
        try:
            self.runners[agent].start(assignment, attempt, path, prompt)
        except _LOCAL_ERRORS:
            self.store.save_attempt(replace(attempt, outcome="failure", ended_at=self.clock()))
            self._escalate(job, "Agent launch failed. Check the runner configuration.")
            return
        self.active[job.issue] = Running(attempt, path, before, retry)
        self.log("started", job.issue, agent=agent, attempt=attempt.id, stage=attempt.job_type)
        try:
            self.queue.sync(job)
        except GitHubError:
            self.log("github_retry", job.issue)

    def _reap(self, *, stopping: bool = False) -> None:
        for number, running in list(self.active.items()):
            runner = self.runners[running.attempt.agent]
            try:
                result = runner.poll(running.attempt.id)
            except (OSError, subprocess.SubprocessError):
                self.log("poll_retry", number, attempt=running.attempt.id)
                continue
            if result is None:
                continue
            del self.active[number]
            job = self.store.get_job(self.github.repo, number)
            job = self._finish(job, running, result)
            if stopping or self.paused:
                continue
            try:
                issue = self.github.get_issue(number)
                if not approved(issue):
                    self._sync(issue, [])
                elif job.pending_sha:
                    self.queue.deliver(replace(job, labels=issue.label_names))
                    self.log("pr_updated", number)
                else:
                    self.queue.sync(replace(job, labels=issue.label_names))
            except MergeBlocked:
                self._escalate(job, "PR changed during execution.")
            except GitHubError:
                self.log("github_retry", number)
            except (OSError, subprocess.SubprocessError, ValueError):
                self._escalate(job, "Could not safely push the verified branch.")

    def _finish(self, job: Job, running: Running, result: Attempt) -> Job:
        reading = self.store.latest_reading(result.agent)
        after = reading.used_pct_5h if reading and reading.observed_at > result.started_at else None
        result = replace(result, quota_after=after)
        until = None
        probe = False
        reason = None
        if result.outcome == "success":
            try:
                sha = completed_head(
                    self.queue.repo, job, running.path, running.before, self.queue.base
                )
                if self.adapter:
                    results = self.adapter.local_checks(running.path)
                    for check in results:
                        self.log("local_check", job.issue, name=check.name, passed=check.passed)
                    if not results or any(not check.passed for check in results):
                        failed = ", ".join(check.name for check in results if not check.passed)
                        reason = f"Local verification failed ({failed or 'no results'})."
                    elif sha != completed_head(
                        self.queue.repo, job, running.path, running.before, self.queue.base
                    ):
                        reason = "The branch changed during local verification."
                logs = job.fix_logs
                if running.retry:
                    logs = (*logs, running.retry.event.logs[-1])
                if not reason:
                    job = replace(job, pending_sha=sha, fix_logs=logs, state=JobState.PR_OPEN)
            except _LOCAL_ERRORS:
                reason = "Expected a new clean commit without protected .github changes."
        elif result.outcome in {"limit", "cancelled"}:
            if result.outcome == "limit":
                until = reading.resets_at_5h if reading else None
                if reading and reading.used_pct_week == 100 and reading.resets_at_week:
                    until = reading.resets_at_week
                if not until or until <= result.ended_at:
                    until = result.ended_at + timedelta(minutes=self.config.default_backoff_minutes)
                    probe = True
                if running.retry:
                    event = replace(running.retry.event, trigger="limit")
                    decision = self.policies.fixer.decide(
                        event, roster(self.config, self.store, self.clock())
                    )
                    if decision.action == "escalate":
                        reason = decision.reason
            job = replace(job, state=JobState.REQUEUED, assigned_agent=None)
        else:
            reason = f"Agent attempt ended with {result.outcome}."
        if reason:
            job = replace(job, state=JobState.ESCALATED, escalation_reason=reason)
        self.store.save_attempt(result, job=job, limited_until=until, probe_required=probe)
        self.policies.estimator.observe(cost_sample(result))
        self.log(
            "finished",
            job.issue,
            attempt=result.id,
            outcome=result.outcome,
            state=job.state,
            limited_until=until.isoformat() if until else None,
        )
        return job

    def shutdown(self) -> None:
        """Cancel our own work and persist outcomes without requiring a network connection."""
        for running in self.active.values():
            self.runners[running.attempt.agent].stop(running.attempt.id)
        self._reap(stopping=True)
