"""Replay recorded JSON at the gh subprocess boundary. All mutations are simulated."""

import json
import subprocess
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from factory.github import GitHubClient, GitHubError, MergeBlocked, factory_labels

FIXTURES = Path(__file__).parents[1] / "fixtures/github"
HEAD = "a" * 40
BRANCH = "agent/7-worktrees"


def recorded(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def response(value):
    return subprocess.CompletedProcess(["gh"], 0, json.dumps(value).encode(), b"")


@pytest.fixture(autouse=True)
def gh(monkeypatch):
    run = Mock(side_effect=AssertionError("unexpected gh command"))
    monkeypatch.setattr(subprocess, "run", run)
    return run


@pytest.fixture
def client():
    return GitHubClient("example/game", timeout=12)


@pytest.fixture
def pull():
    return dict(recorded("pull"), state="open", merged_at=None)


def assert_call(gh, method, path, *, data=None, pages=False, index=-1):
    call = gh.call_args_list[index]
    argv = [
        "gh",
        "api",
        "--hostname",
        "github.com",
        "--method",
        method,
        f"repos/example/game/{path}",
    ]
    if pages:
        argv.extend(["--paginate", "--slurp"])
    if data is not None:
        argv.extend(["--input", "-"])
        assert json.loads(call.kwargs["input"]) == data
    else:
        assert call.kwargs["input"] == b""
    assert call.args == (argv,)
    assert call.kwargs["capture_output"] is True
    assert not call.kwargs.get("shell")
    assert call.kwargs["timeout"] == 12
    assert call.kwargs["env"]["GH_PROMPT_DISABLED"] == "1"


def test_issue_queue_paginates_and_excludes_pulls(client, gh):
    issue = recorded("issue")
    issue["labels"].extend([{"name": "agent-ready"}, {"name": "type:feature"}])
    second = dict(issue, number=8, body=None)
    pr = dict(issue, number=9, pull_request={"url": "example"})
    gh.side_effect = [response([[issue, pr], [second]]), response(issue), response(pr)]
    issues = client.list_issues(label="agent-ready")
    assert_call(gh, "GET", "issues?per_page=100&state=open&labels=agent-ready", pages=True)
    assert [i.number for i in issues] == [7, 8]
    assert {"type:feature", "agent-ready", "enhancement"} <= issues[0].label_names
    assert issues[0].created_at == datetime(2026, 12, 11, 19, 45, 36, tzinfo=UTC)
    assert issues[1].body is None
    assert client.get_issue(7) == issues[0]
    assert_call(gh, "GET", "issues/7")
    with pytest.raises(GitHubError, match="expected an issue"):
        client.get_issue(9)


def test_issue_and_comments_send_literal_redacted_json_over_stdin(client, gh):
    text = '@path "$(touch ignored)"\n{repo} --flag'
    raw = text + " api_key=private-value"
    clean = text + " [REDACTED]"
    comments = recorded("comments")
    gh.side_effect = [response(recorded("issue")), response(comments), response(comments[0][0])]
    assert client.create_issue("Task", raw, labels=("type:test",)).number == 7
    assert_call(
        gh, "POST", "issues", data={"title": "Task", "body": clean, "labels": ["type:test"]}
    )
    discussion = client.list_comments(7)
    assert_call(gh, "GET", "issues/7/comments?per_page=100", pages=True)
    assert client.comment(7, raw) == discussion[0]
    assert_call(gh, "POST", "issues/7/comments", data={"body": clean})


def test_bootstrap_only_creates_missing_names_and_can_be_repeated(client, gh, runner_config):
    expected = {
        "agent-ready",
        "needs-jonathan",
        "factory:running",
        "punch",
        "escaped",
        "must-fix",
        "nice-to-have",
        "factory:fixing:1",
        "factory:fixing:2",
        "factory:assigned:claude",
        "factory:assigned:codex",
        "factory:assigned:agy",
        "type:plan",
        "type:feature",
        "type:fix",
        "type:review",
        "type:polish",
        "type:test",
    }
    labels = recorded("labels")
    existing = [
        {"name": name.upper(), "color": "ffffff"} for name in sorted(expected - {"agent-ready"})
    ]
    created = {"name": "agent-ready", "color": "0e8a16"}
    gh.side_effect = [
        response([*labels, existing]),
        response(created),
        response([*labels, existing, [created]]),
    ]
    assert client.bootstrap_labels(runner_config) == ["agent-ready"]
    assert_call(gh, "GET", "labels?per_page=100", pages=True, index=0)
    assert_call(gh, "POST", "labels", data=created)
    assert client.bootstrap_labels(runner_config) == []
    assert gh.call_count == 3
    assert set(factory_labels(runner_config)) == expected


def test_bootstrap_tracks_custom_agent_and_attempt_count(runner_config):
    runner_config.agents["local"] = runner_config.agents.pop("agy")
    runner_config.max_fix_attempts = 1
    names = factory_labels(runner_config)
    assert "factory:assigned:local" in names
    assert "factory:assigned:agy" not in names
    assert "factory:fixing:1" in names and "factory:fixing:2" not in names


def test_label_edits_are_incremental_and_path_encoded(client, gh):
    gh.side_effect = [
        response([{"name": "punch"}, {"name": "factory:running"}]),
        response([{"name": "punch"}]),
    ]
    assert len(client.add_labels(7, "factory:running")) == 2
    assert_call(gh, "POST", "issues/7/labels", data={"labels": ["factory:running"]})
    assert client.remove_label(7, "type:a/b #1")[0].name == "punch"
    assert_call(gh, "DELETE", "issues/7/labels/type%3Aa%2Fb%20%231")
    with pytest.raises(ValueError):
        client.add_labels(7)
    with pytest.raises(ValueError):
        client.remove_label(7, "..")
    assert gh.call_count == 2


def test_pr_detail_and_renamed_files(client, gh):
    gh.side_effect = [response(recorded("pull")), response(recorded("files"))]
    pr = client.get_pull_request(4)
    assert_call(gh, "GET", "pulls/4")
    assert pr.author == "author" and pr.head_sha == HEAD and pr.base == "main"
    assert pr.merged_at == datetime(2026, 12, 12, 10, 24, 27, tzinfo=UTC)
    files = client.list_files(pr.number)
    assert_call(gh, "GET", "pulls/4/files?per_page=100", pages=True)
    assert len(files) == pr.changed_files
    assert any(f.previous_filename == "prompts/.gitkeep" for f in files)


def test_upsert_opens_updates_then_skips_an_unchanged_pr(client, gh, pull):
    changed = dict(pull, body="Revised")
    gh.side_effect = [
        response([[]]),
        response(pull),
        response([[pull]]),
        response(changed),
        response([[changed]]),
    ]
    fields = dict(head=BRANCH, base="main", title=pull["title"], body=pull["body"])
    assert client.upsert_pull_request(**fields).number == 4
    query = "pulls?per_page=100&state=open&head=example%3Aagent%2F7-worktrees"
    assert_call(gh, "GET", query, pages=True, index=0)
    assert_call(gh, "POST", "pulls", data=fields)
    fields["body"] = "Revised"
    updated = client.upsert_pull_request(**fields)
    assert_call(gh, "PATCH", "pulls/4", data={"title": pull["title"], "body": "Revised"})
    assert client.upsert_pull_request(**fields) == updated
    assert gh.call_count == 5


@pytest.mark.parametrize("case", ["fork", "base", "head", "ambiguous", "closed"])
def test_upsert_never_edits_an_unrelated_pr(client, gh, pull, case):
    if case == "fork":
        pull["head"]["repo"]["full_name"] = "someone/other"
    elif case in ("base", "head"):
        pull[case]["ref"] = "other"
    elif case == "closed":
        pull["state"] = "closed"
    matches = [pull, pull] if case == "ambiguous" else [pull]
    gh.side_effect = [response([matches])]
    with pytest.raises(GitHubError):
        client.upsert_pull_request(head=BRANCH, base="main", title="edit", body="new")
    assert gh.call_count == 1


def test_missing_pages_cannot_trigger_creation(client, gh):
    gh.side_effect = [response([])]
    with pytest.raises(GitHubError, match="response pages"):
        client.upsert_pull_request(head=BRANCH, base="main", title="new", body="")
    assert gh.call_count == 1


def test_upsert_only_accepts_local_branches(client, gh):
    with pytest.raises(ValueError):
        client.upsert_pull_request(head="fork:branch", base="main", title="new", body="")
    gh.assert_not_called()


def test_checks_preserve_pending_failure_and_success_across_pages(client, gh):
    first = recorded("checks")[0]
    check = first["check_runs"][0]
    pending = dict(check, id=43, status="in_progress", conclusion=None, completed_at=None)
    failed = dict(check, id=44, conclusion="failure", output={"summary": "token=private-value"})
    gh.side_effect = [
        response([dict(first, total_count=3), {"total_count": 3, "check_runs": [pending, failed]}])
    ]
    runs = client.list_checks(HEAD)
    assert_call(gh, "GET", f"commits/{HEAD}/check-runs?per_page=100&filter=latest", pages=True)
    assert [run.conclusion for run in runs] == ["success", None, "failure"]
    assert runs[1].completed_at is None
    assert runs[2].summary == "[REDACTED]"


def test_checks_reject_inconsistent_pages_and_unrelated_revision(client, gh):
    page = recorded("checks")[0]
    gh.side_effect = [
        response([dict(page, total_count=2)]),
        response([page]),
        response([{"total_count": 0, "check_runs": []}]),
    ]
    with pytest.raises(GitHubError):
        client.list_checks(HEAD)
    with pytest.raises(GitHubError):
        client.list_checks("b" * 40)
    assert client.list_checks(HEAD) == []


def test_review_states_and_inline_comments(client, gh):
    reviews = recorded("reviews")
    requested = dict(reviews[0][0], id=3, state="CHANGES_REQUESTED", body="Fix the test")
    pending = dict(requested, id=4, state="PENDING", submitted_at=None, user=None)
    gh.side_effect = [
        response([*reviews, [requested, pending]]),
        response(recorded("review_comments")),
        response(requested),
    ]
    items = client.list_reviews(4)
    assert_call(gh, "GET", "pulls/4/reviews?per_page=100", pages=True)
    assert items[-1].author is None and items[-1].submitted_at is None
    assert items[-2].state == "CHANGES_REQUESTED"
    inline = client.list_review_comments(4)
    assert_call(gh, "GET", "pulls/4/comments?per_page=100", pages=True)
    assert inline[0].pull_request_review_id == items[1].id
    assert inline[0].path == "src/task.py"
    review = client.submit_review(4, head_sha=HEAD, event="REQUEST_CHANGES", body="Fix the test")
    assert review == items[-2]
    assert_call(
        gh,
        "POST",
        "pulls/4/reviews",
        data={"commit_id": HEAD, "event": "REQUEST_CHANGES", "body": "Fix the test"},
    )


def test_explicit_merge_pins_checked_head_and_checks_all_pages(client, gh, pull):
    files = recorded("files")[0]
    gh.side_effect = [
        response(pull),
        response([files[:5], files[5:]]),
        response(pull),
        response({"merged": True, "sha": "c" * 40}),
    ]
    assert client.merge_pull_request(4, expected_head=HEAD) == "c" * 40
    assert_call(gh, "PUT", "pulls/4/merge", data={"sha": HEAD})


@pytest.mark.parametrize(
    "case",
    [
        "draft",
        "closed",
        "stale",
        "changed",
        "base",
        "truncated",
        "duplicate",
        "became_draft",
        "retargeted",
        "protected",
        "renamed",
        "unknown_origin",
    ],
)
def test_unsafe_merge_never_sends_put(client, gh, pull, case):
    current = deepcopy(pull)
    files = recorded("files")[0]
    if case == "draft":
        pull["draft"] = True
    elif case == "closed":
        pull["state"] = "closed"
    elif case == "stale":
        pull["head"]["sha"] = "c" * 40
    elif case in ("base", "changed"):
        current["base" if case == "base" else "head"]["sha"] = "d" * 40
    elif case == "truncated":
        files.pop()
    elif case == "duplicate":
        files[-1] = files[0]
    elif case == "became_draft":
        current["draft"] = True
    elif case == "retargeted":
        current["base"]["ref"] = "release"
    elif case == "protected":
        files[-1]["filename"] = ".github/workflows/ci.yml"
    elif case == "renamed":
        files[-1].update(status="renamed", previous_filename=".github/CODEOWNERS")
    else:
        files[-1]["status"] = "renamed"
    gh.side_effect = [response(pull), response([files[:-1], files[-1:]]), response(current)]
    with pytest.raises(MergeBlocked):
        client.merge_pull_request(4, expected_head=HEAD)
    assert all(c.args[0][5] == "GET" for c in gh.call_args_list)


def test_failed_write_is_not_retried_or_reported_as_success(client, gh, pull):
    gh.side_effect = [
        response(pull),
        response(recorded("files")),
        response(pull),
        response({"merged": False, "sha": HEAD}),
    ]
    with pytest.raises(GitHubError, match="did not merge"):
        client.merge_pull_request(4, expected_head=HEAD)
    assert gh.call_count == 4


def test_bad_revision_rejected_before_any_call(client, gh):
    with pytest.raises(ValueError):
        client.merge_pull_request(4, expected_head="main")
    with pytest.raises(ValueError):
        client.list_checks("../main")
    gh.assert_not_called()


def test_unexpected_resource_ids_are_rejected(client, gh):
    gh.side_effect = [response(recorded("issue")), response(recorded("pull"))]
    with pytest.raises(GitHubError, match="issue number"):
        client.get_issue(8)
    with pytest.raises(GitHubError, match="pull request number"):
        client.get_pull_request(9)


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "x/a/b",
        "../game",
        "x/..",
        "example/name?redirect",
        "https://example.invalid/owner/game",
        "x/{repo}",
    ],
)
def test_invalid_repo_is_rejected_before_invocation(bad, gh):
    with pytest.raises(ValueError):
        GitHubClient(bad)
    gh.assert_not_called()


@pytest.mark.parametrize("value", [-1, 0, True, "1/labels"])
def test_reject_unsafe_resource_number(value, client, gh):
    with pytest.raises(ValueError):
        client.comment(value, "invalid")
    gh.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        FileNotFoundError("private-value"),
        subprocess.TimeoutExpired("private-value", 12),
        subprocess.CompletedProcess([], 1, b"private-value", b"private-value"),
        subprocess.CompletedProcess([], 0, b"not json private-value", b""),
        response({"number": 1, "body": "private-value"}),
        response(
            {
                "number": 1,
                "state": "open",
                "title": "private-value",
                "body": None,
                "created_at": "2026-01-01T01:00:00",
                "labels": [],
            }
        ),
    ],
)
def test_failures_do_not_expose_input_or_cli_diagnostics(gh, client, bad):
    gh.side_effect = [bad]
    with pytest.raises(GitHubError) as error:
        client.get_issue(1)
    assert "private-value" not in str(error.value)
    assert gh.call_count == 1


def test_actions_failed_job_output_pinned_and_redacted(client, gh):
    gh.side_effect = [response(recorded("checks"))]
    check = client.list_checks(HEAD)[0]
    assert not client.failed_steps(check)
    check = check.model_copy(
        update={"html_url": "https://github.com/example/game/actions/runs/12/job/42"}
    )
    gh.side_effect = [
        subprocess.CompletedProcess(["gh"], 0, b"token=private-value\nfailed test", b""),
        subprocess.TimeoutExpired(["gh"], 12),
    ]
    assert client.failed_steps(check) == "[REDACTED]\nfailed test"
    assert gh.call_args.args[0] == [
        "gh",
        "run",
        "view",
        "--repo",
        "github.com/example/game",
        "--job",
        "42",
        "--log-failed",
    ]
    assert client.failed_steps(check) == ""
    for url in (
        "https://github.com/example/game/actions/runs/12/job/43",
        "https://github.com/example/other/actions/runs/12/job/42",
    ):
        assert not client.failed_steps(check.model_copy(update={"html_url": url}))
    assert gh.call_count == 3


def test_daemon_can_pin_merge_base(client, gh, pull):
    gh.side_effect = [response(pull)]
    with pytest.raises(MergeBlocked):
        client.merge_pull_request(4, expected_head=HEAD, expected_base="production")
    assert gh.call_count == 1
