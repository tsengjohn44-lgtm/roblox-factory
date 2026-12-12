"""Commit a weekly report to its own remote branch without checking out that branch."""

import tempfile
import tomllib
from pathlib import Path

from .github import GitHubClient
from .metrics import Week
from .worktrees import _git, github_origin


class ReportError(RuntimeError):
    """Safe operator-facing error for an unsafe publication target."""


def _blob(repo: Path, commit: str, path: str) -> str | None:
    entry = _git(repo, "ls-tree", commit, "--", path)
    if not entry:
        return None
    mode, kind, sha = entry.split("\t")[0].split()
    if (mode, kind) != ("100644", "blob"):
        raise ReportError("The weekly path is not a regular report file.")
    return sha


def _heads(repo: Path, head: str, path: str) -> tuple[str, str]:
    """Reuse a report-only branch after a rerun or an interrupted PR request."""
    ref = f"refs/heads/{head}"
    _git(repo, "fetch", "--no-tags", "origin", "refs/heads/main")
    base = _git(repo, "rev-parse", "FETCH_HEAD")
    if not _git(repo, "ls-remote", "--refs", "origin", ref):
        return base, base
    _git(repo, "fetch", "--no-tags", "origin", ref)
    prior = _git(repo, "rev-parse", "FETCH_HEAD")
    if _git(repo, "merge-base", base, prior) == prior:
        return base, base
    changed = _git(repo, "diff", "--name-only", f"{base}...{prior}")
    if changed != path:
        raise ReportError("The weekly branch contains unexpected changes.")
    return base, prior


def _commit(repo: Path, parent: str, path: str, blob: str, title: str) -> str:
    # The temporary index starts from the remote commit, never the operator's index or HEAD.
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        _git(repo, "read-tree", parent, index=index)
        _git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", index=index)
        tree = _git(repo, "write-tree", index=index)
    return _git(repo, "commit-tree", tree, "-p", parent, "-m", title)


def weekly_pr(folder: Path, week: Week, markdown: str) -> tuple[Path, str | None]:
    """Write one report and open or update its PR. Never merge or force push."""
    repo = Path(_git(folder, "rev-parse", "--show-toplevel"))
    project = repo / "pyproject.toml"
    if (
        not project.is_file()
        or tomllib.loads(project.read_text(encoding="utf-8")).get("project", {}).get("name")
        != "roblox-factory"
    ):
        raise ReportError("Run factory report --week inside the coordinator checkout.")

    head = f"reports/weekly/{week.key}"
    path = head + ".md"
    target = repo / path
    if any(p.is_symlink() for p in (target, target.parent, target.parent.parent)):
        raise ReportError("A weekly report path is a symbolic link.")
    github = GitHubClient(github_origin(repo))
    base, parent = _heads(repo, head, path)
    original = _blob(repo, base, path)
    previous = _blob(repo, parent, path)
    title = f"Weekly factory report for {week.key}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        draft = Path(directory) / "report.md"
        draft.write_text(markdown, encoding="utf-8")
        blob = _git(repo, "hash-object", "-w", "--no-filters", str(draft))
        if target.exists():
            current = _git(repo, "hash-object", "--no-filters", path)
            if current not in {original, previous, blob}:
                raise ReportError(
                    "The local weekly report has edits. Preserve them before retrying."
                )
        draft.replace(target)

    if blob == original:
        return target, None
    if blob != previous:
        sha = _commit(repo, parent, path, blob, title)
        _git(repo, "push", "origin", f"{sha}:refs/heads/{head}")
    pr = github.upsert_pull_request(
        head=head,
        base="main",
        title=title,
        body=f"Generated from the coordinator's SQLite metrics for {week.key} UTC.",
    )
    return target, f"https://github.com/{github.repo}/pull/{pr.number}"
