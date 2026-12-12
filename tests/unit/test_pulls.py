"""Only authorize changes with complete, matching PR evidence."""

import pytest
from pydantic import TypeAdapter

from factory.github import ChangedFile, MergeBlocked, Review, ReviewComment
from factory.pulls import inspect_pull


@pytest.fixture
def inspect(database, remote, opened, now):
    def call(*checks):
        return inspect_pull(database, remote, opened, "main", frozenset(checks), now)

    return call


def test_required_runs_complete_and_record_once(inspect, remote, database):
    assert not inspect().ready
    remote.checks = [remote.check("success")]
    assert not inspect("checks", "lint").ready
    remote.checks.append(remote.check(None, name="lint", run_id=12))
    assert not inspect().ready
    assert not database.db.execute("SELECT * FROM checks").fetchall()
    remote.checks[1] = remote.check("success", name="lint", run_id=12)
    assert inspect().ready and inspect().ready
    assert database.db.execute("SELECT count(*) FROM checks").fetchone()[0] == 1
    remote.checks[1] = remote.check("failure", name="lint", run_id=13)
    assert inspect("checks").ready
    assert inspect().failure.trigger == "check_failed"


@pytest.mark.parametrize(
    "field,value",
    [
        ("state", "closed"),
        ("base", "production"),
        ("head", "another"),
        ("head_repo", "other/repo"),
        ("changed_files", 2),
        ("head_sha", "f" * 40),
    ],
)
def test_reject_unexpected_target(remote, inspect, field, value):
    remote.pr = remote.pr.model_copy(update={field: value})
    with pytest.raises(MergeBlocked):
        inspect()


@pytest.mark.parametrize("path", [None, ".github/codeowners", ".GitHub/workflows/test.yml"])
def test_protected_or_incomplete_rename_blocks_all_actions(remote, inspect, path):
    remote.files = [ChangedFile(filename="safe", previous_filename=path, status="renamed")]
    with pytest.raises(MergeBlocked):
        inspect()


def test_drafts_are_never_merged_or_fixed(remote, inspect):
    remote.pr = remote.pr.model_copy(update={"draft": True})
    remote.checks = [remote.check("failure")]
    result = inspect()
    assert not result.ready and not result.failure


def test_review_evidence_and_superseded_requests(remote, inspect, database):
    reviews = TypeAdapter(list[list[Review]]).validate_json(
        (remote.fixtures / "reviews.json").read_bytes()
    )[0]
    remote.inline = TypeAdapter(list[list[ReviewComment]]).validate_json(
        (remote.fixtures / "review_comments.json").read_bytes()
    )[0]
    remote.checks = [remote.check("success")]
    request = reviews[1].model_copy(
        update={"state": "CHANGES_REQUESTED", "commit_id": remote.pr.head_sha}
    )
    remote.reviews = [request]
    event = inspect().failure
    assert event.trigger == "changes_requested" and event.author == "codex"
    assert "Review notes" in event.logs[0] and "Update this line" in event.logs[0]
    remote.reviews = [request.model_copy(update={"commit_id": "b" * 40})]
    assert not inspect().ready and inspect().failure is None
    remote.reviews.append(request.model_copy(update={"state": "APPROVED", "id": 3}))
    assert inspect().ready
    assert database.db.execute("SELECT count(*) FROM reviews").fetchone()[0] == 2
