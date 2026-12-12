from dataclasses import replace

import pytest

from factory.models import JobState
from factory.queue import IssueQueue, approved, mirror


@pytest.fixture
def queue(database, remote, game):
    return IssueQueue(database, remote, game, "main")


def test_labels_preserve_human_metadata_and_keep_branch_title(queue, remote):
    original = remote.get_issue(7)
    job = mirror(remote.repo, original, None)
    job = queue.sync(replace(job, state=JobState.FIXING, assigned_agent="codex"))
    assert job.labels == original.label_names | {
        "factory:assigned:codex",
        "factory:running",
        "factory:fixing:1",
    }
    remote.add_labels(7, "punch")
    event = remote.get_issue(7).model_copy(update={"title": "Renamed job", "body": "new body"})
    refreshed = mirror(remote.repo, event, job)
    assert refreshed.body == "new body" and refreshed.title == original.title
    job = queue.sync(replace(refreshed, state=JobState.REQUEUED, assigned_agent=None))
    assert job.labels == original.label_names | {"punch"}
    assert approved(remote.get_issue(7))
    remote.add_labels(7, "needs-jonathan")
    assert not approved(remote.get_issue(7))


def test_missing_or_ambiguous_route_is_held_on_reapproval(queue, remote):
    remote.remove_label(7, "type:feature")
    job = mirror(remote.repo, remote.get_issue(7), None)
    assert job.escalation_reason
    job = queue.sync(replace(job, state=JobState.ESCALATED))
    remote.remove_label(7, "needs-jonathan")
    remote.add_labels(7, "type:feature", "type:fix", "agent-ready")
    assert mirror(remote.repo, remote.get_issue(7), job).escalation_reason


@pytest.mark.parametrize("reference", ["PR #4", "https://github.com/example/game/pull/4"])
def test_review_uses_original_agent_identity(queue, opened, reference):
    queue.store.save_job(opened)
    review = replace(opened, issue=12, body=f"Inspect {reference}", pr_number=None, pr_author=None)
    assert queue.review_author(review) == "codex"
    assert queue.review_author(replace(review, body=reference + " and PR #8")) is None
    assert queue.review_author(replace(review, body="https://github.com/other/game/pull/4")) is None
