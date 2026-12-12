"""Render a trusted stage template once, treating all job text as literal data."""

from pathlib import Path

from ..models import Job, JobType
from ..redaction import redact

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def render_prompt(
    job: Job,
    worktree: Path,
    *,
    failure_log: str = "",
    review_comments: str = "",
    prompts: Path = PROMPTS,
) -> str:
    fixing = job.job_type == JobType.FIX or failure_log or review_comments
    stage = "fix-from-failure" if fixing else job.job_type.value
    template = (prompts / f"{stage}.md").read_text(encoding="utf-8")
    rules = worktree / "AGENTS.md"
    if rules.is_symlink():
        raise ValueError("repository rules must be a local file")
    return redact(
        template.format(
            issue_title=job.title,
            issue_body=job.body,
            failure_log=failure_log,
            review_comments=review_comments,
            repo_rules=rules.read_text(encoding="utf-8") if rules.exists() else "",
        )
    )
