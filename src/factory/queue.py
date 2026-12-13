"""Reconcile GitHub approvals, lifecycle labels and durable local transitions."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from .github import GitHubClient, Issue, MergeBlocked
from .models import Job, JobState, JobType
from .pulls import verify_target
from .redaction import redact
from .store import Store
from .worktrees import branch_name, push_job

_ACTIVE = {JobState.ASSIGNED, JobState.RUNNING, JobState.FIXING}
_TERMINAL = {JobState.ESCALATED, JobState.MERGED}
_MARKER = "<!-- factory:escalated -->"


def approved(issue: Issue) -> bool:
    return (
        issue.state == "open"
        and "agent-ready" in issue.label_names
        and "needs-jonathan" not in issue.label_names
    )


def mirror(game: str, issue: Issue, previous: Job | None) -> Job:
    """Keep the original branch slug stable even if the GitHub title changes."""
    labels = issue.label_names
    types = [kind for kind in JobType if f"type:{kind}" in labels]
    job = previous or Job(
        game, issue.number, types[0] if types else JobType.FEATURE, issue.created_at, issue.title
    )
    job = replace(job, labels=labels, body=issue.body or "")
    if not job.pr_number and not job.pending_sha and not job.escalation_reason:
        if len(types) != 1:
            job = replace(job, escalation_reason="Apply exactly one supported type label.")
        else:
            job = replace(job, job_type=types[0])
    return job


def desired_labels(job: Job) -> set[str]:
    result = set()
    if job.state == JobState.ESCALATED:
        result.add("needs-jonathan")
    elif job.state not in _TERMINAL:
        if job.assigned_agent:
            result.add(f"factory:assigned:{job.assigned_agent}")
        if job.state in {JobState.RUNNING, JobState.FIXING}:
            result.add("factory:running")
        if job.state == JobState.FIXING:
            result.add(f"factory:fixing:{len(job.fix_logs) + 1}")
    return result


@dataclass
class IssueQueue:
    store: Store
    github: GitHubClient
    repo: Path
    base: str

    def review_author(self, job: Job) -> str | None:
        """Resolve a review issue's target to a known agent, never a shared GitHub login."""
        pattern = rf"(?:\bPR\s+#|https://github\.com/{re.escape(job.game)}/pull/)([1-9]\d*)\b"
        targets = set(re.findall(pattern, f"{job.title}\n{job.body}", re.IGNORECASE))
        if len(targets) != 1:
            return None
        number = targets.pop()
        for other in self.store.jobs(job.game):
            if str(other.pr_number) == number:
                return other.pr_author
        return None

    def snapshot(self) -> list[Issue]:
        """Also reconcile approvals revoked in flight and auto-closed issues after a merge."""
        issues = {i.number: i for i in self.github.list_issues(label="agent-ready")}
        for job in self.store.jobs(self.github.repo):
            if job.issue not in issues and ("agent-ready" in job.labels or job.state in _ACTIVE):
                issues[job.issue] = self.github.get_issue(job.issue)
        return sorted(issues.values(), key=lambda i: (i.created_at, i.number))

    def sync(self, job: Job) -> Job:
        """Write intent first. On ambiguous GitHub writes, reconcile on the next poll."""
        if self.store.get_job(job.game, job.issue) != job:
            self.store.save_job(job)
        wanted = desired_labels(job)
        labels = job.labels
        if missing := wanted - labels:
            labels = frozenset(
                label.name for label in self.github.add_labels(job.issue, *sorted(missing))
            )
        if job.state == JobState.ESCALATED and job.escalation_reason:
            if not any(_MARKER in c.body for c in self.github.list_comments(job.issue)):
                reason = redact(job.escalation_reason)
                self.github.comment(
                    job.issue,
                    f"{_MARKER}\nNeeds Jonathan's review. {reason}\n"
                    f"Completed automatic fixes: {len(job.fix_logs)}. "
                    f"Last agent: {job.assigned_agent or job.pr_author or 'none'}.",
                )
        for name in sorted(labels - wanted):
            if name == "factory:running" or name.startswith(
                ("factory:assigned:", "factory:fixing:")
            ):
                self.github.remove_label(job.issue, name)
                labels = labels - {name}
        # Remove the queue marker last, so interrupted cleanup remains discoverable.
        if job.state in _TERMINAL and "agent-ready" in labels:
            self.github.remove_label(job.issue, "agent-ready")
            labels = labels - {"agent-ready"}
        if labels != job.labels or job.escalation_reason:
            job = replace(job, labels=labels, escalation_reason=None)
            self.store.save_job(job)
        return job

    def deliver(self, job: Job) -> Job:
        """Replay a pinned push/PR write without rerunning the agent or spending another fix."""
        if not job.pending_sha:
            raise ValueError("missing pending revision")
        if job.pr_number:
            pr = self.github.get_pull_request(job.pr_number)
            if pr.state != "open" or pr.draft or pr.head_sha not in {job.head_sha, job.pending_sha}:
                raise MergeBlocked("PR changed before the fix could be pushed.")
            verify_target(job, pr, self.base, pr.head_sha)
        push_job(self.repo, job)
        pr = self.github.upsert_pull_request(
            head=branch_name(job), base=self.base, title=job.title, body=f"Closes #{job.issue}"
        )
        verify_target(job, pr, self.base, job.pending_sha)
        return self.sync(
            replace(
                job,
                state=JobState.PR_OPEN,
                pr_number=pr.number,
                pr_created_at=pr.created_at or job.pr_created_at,
                pr_author=job.pr_author or job.assigned_agent,
                head_sha=job.pending_sha,
                pending_sha=None,
            )
        )

    def merged(self, job: Job, at: datetime) -> Job:
        return self.sync(replace(job, state=JobState.MERGED, merged_at=at, assigned_agent=None))
