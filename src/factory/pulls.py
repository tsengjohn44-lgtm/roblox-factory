"""Translate a single verified PR revision into metrics and a coordinator action."""

from dataclasses import dataclass
from datetime import datetime

from .github import GitHubClient, MergeBlocked, PullRequest, Review
from .models import FixEvent, Job, JobState
from .redaction import redact
from .store import Store
from .worktrees import branch_name


@dataclass(frozen=True)
class Inspection:
    state: JobState
    failure: FixEvent | None = None
    ready: bool = False
    merged_at: datetime | None = None


def verify_target(job: Job, pr: PullRequest, base: str, sha: str) -> None:
    if (
        (pr.head_repo or "").casefold() != job.game.casefold()
        or pr.head != branch_name(job)
        or pr.base != base
        or pr.head_sha != sha
        or (job.pr_number and job.pr_number != pr.number)
    ):
        raise MergeBlocked("Unexpected PR repository, branch or revision.")


def _paths(github: GitHubClient, pr: PullRequest) -> tuple[str, ...]:
    paths = []
    for file in github.verified_files(pr):
        paths.append(file.filename)
        if file.previous_filename:
            paths.append(file.previous_filename)
    return tuple(paths)


def _requests(store: Store, github: GitHubClient, pr: PullRequest) -> list[Review]:
    """Only a later decision by the same reviewer supersedes a change request."""
    latest = {}
    for review in github.list_reviews(pr.number):
        state = review.state.upper()
        if state == "PENDING":
            continue
        if not review.submitted_at:
            raise MergeBlocked("Unverified review state.")
        store.record_review(github.repo, pr.number, str(review.id), review.submitted_at, state)
        if state not in {"APPROVED", "CHANGES_REQUESTED"}:
            continue
        key = review.author or review.id
        previous = latest.get(key)
        if previous is None or (review.submitted_at, review.id) > (
            previous.submitted_at,
            previous.id,
        ):
            latest[key] = review
    return [r for r in latest.values() if r.state.upper() == "CHANGES_REQUESTED"]


def inspect_pull(
    store: Store, github: GitHubClient, job: Job, base: str, required: frozenset[str], now: datetime
) -> Inspection:
    if not job.pr_number or not job.head_sha or not job.pr_author:
        raise MergeBlocked("Missing PR identity.")
    pr = github.get_pull_request(job.pr_number)
    verify_target(job, pr, base, job.head_sha)
    if pr.merged_at:
        return Inspection(JobState.MERGED, merged_at=pr.merged_at)
    if pr.state != "open":
        raise MergeBlocked("PR closed without merging.")
    paths = _paths(github, pr)
    if pr.draft:
        return Inspection(JobState.PR_OPEN)

    runs = [r for r in github.list_checks(pr.head_sha) if not required or r.name in required]
    complete = (
        bool(runs)
        and required.issubset({r.name for r in runs})
        and all(r.status == "completed" and r.conclusion for r in runs)
    )
    failures = [r for r in runs if r.conclusion != "success"]
    if complete:
        run_id = pr.head_sha + ":" + ",".join(sorted(str(r.id) for r in runs))
        started = min((r.started_at for r in runs if r.started_at), default=now)
        store.record_check(job.game, pr.number, run_id, started, not failures)

    requests = _requests(store, github, pr)
    current = {r.id: r for r in requests if r.commit_id == pr.head_sha}
    evidence = []
    if complete:
        for run in failures:
            details = run.text or github.failed_steps(run)
            evidence.append(f"{run.name} ({run.conclusion})\n{run.summary or ''}\n{details}")
    if current:
        evidence.extend(r.body or "Changes requested" for r in current.values())
        for comment in github.list_review_comments(pr.number):
            if comment.pull_request_review_id in current:
                evidence.append(f"{comment.path}: {comment.body}")
    if evidence:
        event = FixEvent(
            job,
            job.pr_author,
            "changes_requested" if current else "check_failed",
            paths,
            len(job.fix_logs),
            (*job.fix_logs, redact("\n".join(evidence))[:16000]),
        )
        return Inspection(JobState.REVIEWING if current else JobState.CHECKING, event)
    if not complete:
        return Inspection(JobState.CHECKING)
    # An unresolved request from an older head waits for re-review, never another blind fix.
    return Inspection(JobState.REVIEWING, ready=not requests)
