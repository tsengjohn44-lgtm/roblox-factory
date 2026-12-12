"""Repository-scoped GitHub operations through the authenticated gh CLI."""

import json
import math
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import quote, urlencode

from pydantic import (
    AfterValidator,
    AliasPath,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    TypeAdapter,
    ValidationError,
)

from .config import Config
from .models import JobType
from .redaction import redact

type Text = Annotated[str, AfterValidator(redact)]
type State = Literal["open", "closed"]


class GitHubError(RuntimeError):
    """The CLI failed or returned an incomplete or unexpected response."""


class MergeBlocked(GitHubError):
    """The reviewed change cannot be verified as safe to merge."""


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)


class Label(_Record):
    name: str


class Issue(_Record):
    number: PositiveInt
    title: Text
    body: Text | None
    created_at: AwareDatetime
    state: State
    labels: tuple[Label, ...]
    pull_request: dict | None = None

    @property
    def label_names(self) -> frozenset[str]:
        return frozenset(label.name for label in self.labels)


class PullRequest(_Record):
    number: PositiveInt
    created_at: AwareDatetime | None = None
    title: Text
    body: Text | None
    state: State
    draft: bool
    merged_at: AwareDatetime | None
    author: str | None = Field(None, validation_alias=AliasPath("user", "login"))
    head: str = Field(validation_alias=AliasPath("head", "ref"))
    head_sha: str = Field(validation_alias=AliasPath("head", "sha"))
    head_repo: str | None = Field(None, validation_alias=AliasPath("head", "repo", "full_name"))
    base: str = Field(validation_alias=AliasPath("base", "ref"))
    base_sha: str = Field(validation_alias=AliasPath("base", "sha"))
    # Only the detail endpoint guarantees a file count.
    changed_files: int | None = None


class ChangedFile(_Record):
    filename: str
    status: str
    previous_filename: str | None = None

    @property
    def touches_github(self) -> bool:
        paths = (self.filename, self.previous_filename or "")
        return any(path.partition("/")[0].casefold() == ".github" for path in paths)


class CheckRun(_Record):
    id: PositiveInt
    name: str
    head_sha: str
    status: str
    conclusion: str | None
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    html_url: str
    summary: Text | None = Field(None, validation_alias=AliasPath("output", "summary"))
    text: Text | None = Field(None, validation_alias=AliasPath("output", "text"))


class _CheckPage(_Record):
    total_count: int
    check_runs: tuple[CheckRun, ...]


class Review(_Record):
    id: PositiveInt
    author: str | None = Field(None, validation_alias=AliasPath("user", "login"))
    state: str
    body: Text | None
    submitted_at: AwareDatetime | None = None
    commit_id: str | None = None


class Comment(_Record):
    id: PositiveInt
    author: str | None = Field(None, validation_alias=AliasPath("user", "login"))
    body: Text
    created_at: AwareDatetime


class ReviewComment(Comment):
    pull_request_review_id: PositiveInt
    path: str
    line: int | None = None


class _MergeResult(_Record):
    merged: bool
    sha: str


def _number(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("expected a positive issue or PR number")
    return value


def _sha(value: str) -> str:
    if not re.fullmatch("[a-f0-9]{40}", value):
        raise ValueError("expected a full commit SHA")
    return value


def _label(name: str) -> str:
    if not name.strip() or name in {".", ".."}:
        raise ValueError("invalid label name")
    return name


def factory_labels(config: Config) -> dict[str, str]:
    """Label names and default colors for the job lifecycle and playtest metrics."""
    return {
        "agent-ready": "0e8a16",
        "factory:running": "1d76db",
        "needs-jonathan": "b60205",
        "punch": "fbca04",
        "must-fix": "d93f0b",
        "nice-to-have": "c2e0c6",
        "escaped": "e99695",
        **{f"type:{kind.value}": "5319e7" for kind in JobType},
        **{f"factory:assigned:{agent}": "0052cc" for agent in config.agents},
        **{f"factory:fixing:{n}": "d93f0b" for n in range(1, config.max_fix_attempts + 1)},
    }


@dataclass(frozen=True)
class GitHubClient:
    """Use explicit owner/repo endpoints. Never infer the target from the current checkout."""

    repo: str
    timeout: float = 30

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[\w-]+/[\w.-]+", self.repo, re.ASCII) or self.repo.split("/")[1] in {
            ".",
            "..",
        }:
            raise ValueError("expected owner/repository")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("expected a finite positive timeout")

    def _request[T](
        self,
        method: str,
        path: str,
        response: type[T],
        *,
        data: dict | None = None,
        paginate: bool = False,
    ) -> T:
        argv = [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            method,
            f"repos/{self.repo}/{path}",
        ]
        if paginate:
            argv.extend(["--paginate", "--slurp"])
        if data is not None:
            argv.extend(["--input", "-"])
        # No issue text, credentials or CLI diagnostics in argv or raised errors.
        operation = f"GitHub {method} {path.split('/')[0].split('?')[0]}"
        try:
            result = subprocess.run(
                argv,
                input=json.dumps(data).encode() if data is not None else b"",
                capture_output=True,
                timeout=self.timeout,
                env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
            )
        except subprocess.TimeoutExpired:
            raise GitHubError(f"{operation} timed out") from None
        except OSError:
            raise GitHubError(f"{operation} could not execute gh") from None
        if result.returncode:
            raise GitHubError(f"{operation} failed (gh exit {result.returncode})")
        try:
            return TypeAdapter(response).validate_json(result.stdout, strict=True)
        except ValidationError:
            raise GitHubError(f"{operation} returned an invalid response") from None

    def _list[T](self, path: str, item: type[T], **filters: str) -> list[T]:
        query = urlencode({"per_page": 100, **filters})
        pages = self._request("GET", f"{path}?{query}", list[list[item]], paginate=True)
        # Even a genuinely empty collection has one page ([[]] with --slurp).
        if not pages:
            raise GitHubError("GitHub returned no response pages")
        return [entry for page in pages for entry in page]

    def list_issues(
        self, *, label: str | None = None, state: State | Literal["all"] = "open"
    ) -> list[Issue]:
        """GitHub also returns pull requests from the repository issues endpoint."""
        filters = {"labels": _label(label)} if label is not None else {}
        issues = self._list("issues", Issue, state=state, **filters)
        return [issue for issue in issues if issue.pull_request is None]

    def get_issue(self, number: int) -> Issue:
        issue = self._request("GET", f"issues/{_number(number)}", Issue)
        if issue.number != number:
            raise GitHubError("unexpected issue number")
        if issue.pull_request is not None:
            raise GitHubError("expected an issue, received a pull request")
        return issue

    def create_issue(self, title: str, body: str, *, labels: tuple[str, ...] = ()) -> Issue:
        data = {"title": redact(title), "body": redact(body), "labels": [_label(n) for n in labels]}
        return self._request("POST", "issues", Issue, data=data)

    def list_labels(self) -> list[Label]:
        return self._list("labels", Label)

    def protect_main(self, checks: list[str]) -> None:
        """Require the template checks and code-owner approval even for administrators."""
        if not checks or not all(name.strip() for name in checks):
            raise ValueError("missing required checks")
        data = {
            "required_status_checks": {"strict": True, "contexts": checks},
            "enforce_admins": True,
            "required_pull_request_reviews": {
                "dismiss_stale_reviews": True,
                "require_code_owner_reviews": True,
                "required_approving_review_count": 0,
            },
            "restrictions": None,
            "allow_force_pushes": False,
            "allow_deletions": False,
        }
        applied = self._request("PUT", "branches/main/protection", dict, data=data)
        status = applied.get("required_status_checks") or {}
        reviews = applied.get("required_pull_request_reviews") or {}
        admins = applied.get("enforce_admins") or {}
        if (
            not status.get("strict")
            or not set(checks).issubset(status.get("contexts", []))
            or not reviews.get("require_code_owner_reviews")
            or not admins.get("enabled")
        ):
            raise GitHubError("could not confirm branch protection")

    def bootstrap_labels(self, config: Config) -> list[str]:
        """Create missing names only. Preserve existing colors, descriptions and human labels."""
        existing = {label.name.casefold() for label in self.list_labels()}
        created = []
        for name, color in factory_labels(config).items():
            if name.casefold() not in existing:
                self._request("POST", "labels", Label, data={"name": name, "color": color})
                existing.add(name.casefold())
                created.append(name)
        return created

    def add_labels(self, number: int, *names: str) -> list[Label]:
        if not names:
            raise ValueError("at least one label is required")
        return self._request(
            "POST",
            f"issues/{_number(number)}/labels",
            list[Label],
            data={"labels": [_label(name) for name in names]},
        )

    def remove_label(self, number: int, name: str) -> list[Label]:
        path = f"issues/{_number(number)}/labels/{quote(_label(name), safe='')}"
        return self._request("DELETE", path, list[Label])

    def list_comments(self, number: int) -> list[Comment]:
        """Return discussion comments on an issue or pull request."""
        return self._list(f"issues/{_number(number)}/comments", Comment)

    def comment(self, number: int, body: str) -> Comment:
        return self._request(
            "POST", f"issues/{_number(number)}/comments", Comment, data={"body": redact(body)}
        )

    def list_pull_requests(
        self, *, head: str | None = None, state: State | Literal["all"] = "open"
    ) -> list[PullRequest]:
        filters = {"head": f"{self.repo.split('/')[0]}:{head}"} if head is not None else {}
        return self._list("pulls", PullRequest, state=state, **filters)

    def get_pull_request(self, number: int) -> PullRequest:
        pr = self._request("GET", f"pulls/{_number(number)}", PullRequest)
        if pr.number != number:
            raise GitHubError("unexpected pull request number")
        return pr

    def upsert_pull_request(self, *, head: str, base: str, title: str, body: str) -> PullRequest:
        """Open a PR for an already pushed branch or refresh its existing PR in this repo."""
        if not head.strip() or not base.strip() or ":" in head or ":" in base:
            raise ValueError("expected local branch names")
        data = {"title": redact(title), "body": redact(body)}
        matches = self.list_pull_requests(head=head)
        if not matches:
            return self._request(
                "POST", "pulls", PullRequest, data={**data, "head": head, "base": base}
            )
        if len(matches) != 1:
            raise GitHubError("ambiguous pull request head")
        pr = matches[0]
        if (
            pr.state != "open"
            or (pr.head_repo or "").casefold() != self.repo.casefold()
            or pr.head != head
            or pr.base != base
        ):
            raise GitHubError("pull request repository or branch mismatch")
        if (pr.title, pr.body or "") == (data["title"], data["body"]):
            return pr
        return self._request("PATCH", f"pulls/{pr.number}", PullRequest, data=data)

    def list_files(self, number: int) -> list[ChangedFile]:
        return self._list(f"pulls/{_number(number)}/files", ChangedFile)

    def list_checks(self, head_sha: str) -> list[CheckRun]:
        """Fetch the latest check runs for an exact commit, including in-progress runs."""
        path = f"commits/{_sha(head_sha)}/check-runs?per_page=100&filter=latest"
        pages = self._request("GET", path, list[_CheckPage], paginate=True)
        runs = [run for page in pages for run in page.check_runs]
        if (
            not pages
            or any(page.total_count != len(runs) for page in pages)
            or any(run.head_sha != head_sha for run in runs)
            or len({run.id for run in runs}) != len(runs)
        ):
            raise GitHubError("incomplete or inconsistent check runs")
        return runs

    def failed_steps(self, run: CheckRun) -> str:
        """Actions often returns empty check output. Fetch only this repo's exact job."""
        pattern = rf"https://github\.com/{re.escape(self.repo)}/actions/runs/[0-9]+/job/{run.id}"
        if not re.fullmatch(pattern, run.html_url, re.IGNORECASE):
            return ""
        try:
            result = subprocess.run(
                [
                    "gh",
                    "run",
                    "view",
                    "--repo",
                    f"github.com/{self.repo}",
                    "--job",
                    str(run.id),
                    "--log-failed",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout,
                env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
            )
        except (subprocess.TimeoutExpired, OSError):
            return ""
        if result.returncode:
            return ""
        return redact(result.stdout.decode("utf-8", errors="replace"))[-12000:]

    def list_reviews(self, number: int) -> list[Review]:
        return self._list(f"pulls/{_number(number)}/reviews", Review)

    def list_review_comments(self, number: int) -> list[ReviewComment]:
        return self._list(f"pulls/{_number(number)}/comments", ReviewComment)

    def submit_review(
        self,
        number: int,
        *,
        head_sha: str,
        event: Literal["APPROVE", "COMMENT", "REQUEST_CHANGES"],
        body: str,
    ) -> Review:
        data = {"commit_id": _sha(head_sha), "event": event, "body": redact(body)}
        return self._request("POST", f"pulls/{_number(number)}/reviews", Review, data=data)

    def verified_files(self, pr: PullRequest) -> list[ChangedFile]:
        """Require a complete path list and check both sides of every rename."""
        files = self.list_files(pr.number)
        if (
            not files
            or len(files) != pr.changed_files
            or len({f.filename for f in files}) != len(files)
        ):
            raise MergeBlocked("incomplete pull request file list")
        for file in files:
            if file.touches_github or (file.status == "renamed" and not file.previous_filename):
                raise MergeBlocked("protected or unverified pull request path")
        return files

    def merge_pull_request(
        self, number: int, *, expected_head: str, expected_base: str | None = None
    ) -> str:
        """Merge a caller-approved revision only after checking both sides of every rename."""
        _sha(expected_head)
        pr = self.get_pull_request(number)
        if pr.state != "open" or pr.draft or pr.head_sha != expected_head:
            raise MergeBlocked("pull request is not open at the expected revision")
        if expected_base is not None and pr.base != expected_base:
            raise MergeBlocked("pull request retargeted")
        self.verified_files(pr)
        current = self.get_pull_request(number)
        if (
            current.draft
            or current.state != "open"
            or current.base != pr.base
            or current.base_sha != pr.base_sha
            or current.head_sha != pr.head_sha
            or current.changed_files != pr.changed_files
        ):
            raise MergeBlocked("pull request changed during file inspection")
        result = self._request(
            "PUT", f"pulls/{number}/merge", _MergeResult, data={"sha": expected_head}
        )
        if not result.merged:
            raise GitHubError("GitHub did not merge the pull request")
        return result.sha
