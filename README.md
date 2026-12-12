# roblox-factory

A local coordinator for coding agents. The design uses GitHub issues as a queue
and pull request checks to verify work. Platform-specific code lives in adapters.

Milestone 5 adds a GitHub CLI client and label setup. The daemon, coordinator
CLI and platform template are planned in
[CODEX_BUILD.md](CODEX_BUILD.md).

## Development

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), Git and
tmux. Use Python 3.12 or newer. From the repository root, run

```sh
uv sync --locked
uv run ruff format --check
uv run ruff check
uv run pytest
```

The tests run offline after setup. Pytest excludes the `human` marker by default,
including in CI. Once the policy specifications exist, run them separately with
`uv run pytest -m human`.

Read [AGENTS.md](AGENTS.md) before contributing. Keep each milestone in its own
pull request and wait for approval before starting the next one.

## Configuration and storage

Validate the example and try the schema without touching your home directory.

```sh
uv run python - <<'PY'
from pathlib import Path
from factory.config import load_config
from factory.store import Store

config = load_config(Path("config.example.yaml"))
print(config.routing)
with Store(":memory:") as store:
    print(store.db.execute("PRAGMA user_version").fetchone()[0])
PY
```

By default, `load_config()` reads `~/.factory/config.yaml` and `Store()` opens
`~/.factory/factory.db`. The example uses a 30-minute freshness window and
three $20 monthly subscriptions. Before running a provider, replace its
`<model>` placeholders and verify its limit patterns. Older configurations
need the standalone `{model}` argument shown in the example commands.

The store expects timezone-aware timestamps and normalizes them to UTC.
Use one stable game identifier per repository. Each check record represents
the combined required checks for one PR run. A rerun needs a new ID.
First-pass rates include pending PRs in the denominator. Usage is unknown
when a reading is missing or a counter decreases. Record the monthly cost
from `config.monthly_cost` for each UTC month to allocate it by attempt count.

## Quota sensors

Import the sensors from `factory.sensors` and pass each one a loaded `Config`.
`read()` returns a `QuotaReading` with percentages **used**, or `None` when
no usable window is available. Missing windows stay unknown.

- `ClaudeStatuslineSensor` reads `~/.factory/quota/claude.json`. The file's
  modification time is the observation time. After `stale_after_minutes`,
  trust falls to 30% of its configured value. The cache writer is planned for M10.
- `CodexSessionsSensor` compares event timestamps across JSONL files under
  `~/.codex/sessions/`. Reuse the instance to skip unchanged files between polls.
- `AgyUsageSensor` runs `agy usage` with a ten-second timeout. Set
  `agy_model_group` to the group your models use (default `Gemini Models`).
  It ignores expired windows. Cached figures can still look current until reset.

See the [fixture notes](tests/fixtures/quota/README.md) for local verification gaps.

## Agent runners

Run `uv run pytest tests/e2e/test_runner.py` to exercise the runners with
`FakeAgent`, temporary repositories and real detached tmux sessions. No
provider login or network access is needed for this test.

Construct `ClaudeRunner`, `CodexRunner` or `AgyRunner` from its module under
`factory.runners` with a loaded config and the game repository path.

1. `launch(assignment, attempt)` creates or resumes `agent/<issue>-<slug>`
   under `~/.codex/worktrees/` and returns the path. It renders a template
   from [prompts](prompts) with the game's rules and issue text. Pass
   `failure_log` or `review_comments` to render a fix prompt. Use
   `start(assignment, attempt, worktree, prompt)` for an already prepared job.
2. Each attempt gets a named window on a dedicated tmux server. The worker
   enforces `timeout_minutes` independently of polling. Both output streams
   go to `~/.factory/logs/attempts/<id>.log` with credential redaction.
   Use a unique attempt ID for every run.
3. `poll(attempt.id)` returns `None` while running, then returns the finished
   attempt once. `stop(attempt.id)` cancels that attempt. Poll to collect it.
4. Keep the worktree for follow-up edits or use
   `factory.worktrees.remove_worktree(repo, job, path)` on a clean checkout.
   The local branch remains available for the GitHub integration.

The example commands use subscription logins and each CLI's own permission
controls. The runner checks the worktree and launch directory. A Git worktree
alone does not sandbox the process. Use trusted repositories and configuration.

## GitHub client

`factory.github.GitHubClient` uses an authenticated GitHub CLI with
`gh api --paginate --slurp` support. Give it the full repository name on
GitHub.com. For example, to read the approved issue queue, use

```python
from factory.github import GitHubClient

github = GitHubClient("owner/game")
for issue in github.list_issues(label="agent-ready"):
    print(issue.number, issue.title, sorted(issue.label_names))
```

`github.bootstrap_labels(config)` creates missing lifecycle, job type and
playtest labels. It uses the configured agent names and maximum fix attempts.
It preserves existing labels and their colors. Use `add_labels` and
`remove_label` to change individual labels on an issue or PR.

For an already pushed branch, `upsert_pull_request` opens a PR or updates
the matching open PR. Pass its `head_sha` to `list_checks`. Discussion
comments, submitted reviews and inline feedback are available separately
through `list_comments`, `list_reviews` and `list_review_comments`.

Merging requires an explicit `merge_pull_request` call with the reviewed
head SHA. The caller decides whether reviews and checks permit a merge.
The client refuses protected `.github/` changes, including renames, and
blocks an incomplete file list or a revision change during inspection.
Failures raise `GitHubError` without exposing raw CLI diagnostics. Inspect
remote state after a write timeout before retrying.

The [offline fixtures](tests/fixtures/github/README.md) need no GitHub login.
