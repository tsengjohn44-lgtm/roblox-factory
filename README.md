# roblox-factory

Run a coordinator on a Mac to turn approved GitHub issues into checked pull
requests. Each job gets a Git worktree, a local subscription CLI and a tmux
worker. GitHub Actions verifies the result. The coordinator can retry a failed
change, ask for human review or merge an eligible PR.

## Start here — create your first Roblox project on a Mac

You'll create a sample project called `test-obby` in a temporary folder.
This preview only creates files on your Mac. You can try it without signing
in to an AI agent, opening Roblox Studio or publishing anything.

1. **Open the project in Terminal.** If you already have the
   `roblox-factory` folder, open Terminal, type `cd` followed by a space,
   drag the folder from Finder into Terminal and press Return.
   If you need to download it first, follow [Install on macOS](#install-on-macos)
   through the `cd roblox-factory` line, then come back here.
2. **Check that you have uv.** Type `uv --version` and press Return.
   If you see a version number, you're ready. If Terminal says
   `command not found`, [install uv](https://docs.astral.sh/uv/getting-started/installation/)
   and reopen Terminal in the project folder.
3. **Create the sample.** Copy this whole block into Terminal and press Return.

   ```sh
   preview_dir="$(mktemp -d)" &&
   uv run --locked factory new-game test-obby --platform roblox --dry-run --output-dir "$preview_dir" &&
   open "$preview_dir/test-obby"
   ```

4. **Check the result.** Terminal should print `Local preview` and Finder
   should open the `test-obby` folder. Look for `README.md`, `src` (game code)
   and `tests` (checks for the code). The setup instructions printed after
   `Local preview` are for later. You're done with the preview.

When you're ready to run agents, finish [installing the coordinator](#install-on-macos)
and follow [Creating a game](#creating-a-game) with a fresh game name.
The [architecture guide](docs/architecture.md) explains how jobs run, and
the [adapter guide](docs/adapters.md) explains how games are checked.

## Install on macOS

Install Git, [uv](https://docs.astral.sh/uv/getting-started/installation/),
tmux and [GitHub CLI](https://cli.github.com/). With Homebrew you can run
`brew install git uv tmux gh`. The coordinator requires Python 3.12 or newer.
Run the following from a directory where you keep repositories. Replace
`OWNER` with the owner of this private repository.

```sh
gh auth login
gh repo clone OWNER/roblox-factory
cd roblox-factory
./scripts/bootstrap.sh
source .venv/bin/activate
factory --help
```

Bootstrap runs `uv sync --locked` and `factory init`. It creates the local
database, log directories, quota cache directory and a copy of
[config.example.yaml](config.example.yaml) in
`~/.factory/`. Rerunning applies outstanding database migrations and keeps
your config, job history and pause/stop flags. Keep this directory private.
In a new terminal activate the environment again or use `uv run factory` from
the coordinator checkout.

For a local preview without provider accounts, pass `--no-statusline` to
bootstrap and try [creating a game](#creating-a-game) with `--dry-run`.
The [offline tests](#development) also work without provider logins.

### Configure the agents

1. Install and sign in to [Claude Code](https://code.claude.com/docs/en/setup),
   [Codex CLI](https://developers.openai.com/codex/cli/) and
   [Antigravity CLI](https://antigravity.google/docs/cli/commands/usage/)
   (`agy` 1.5.22 or later) with subscription accounts. Use the same Mac user
   and PATH that will run the daemon. Keep agent API keys out of the environment,
   YAML, prompts and repositories.
2. In `~/.factory/config.yaml` replace every `<model>` for the cheap, standard
   and strong tiers. Use model names available to your accounts. Check the
   command arrays against `claude --help`, `codex exec --help` and `agy --help`.
   Keep `{model}` and `{prompt}` as separate arguments. Update the quota error
   patterns and match `agy_model_group` to `agy usage`.
3. If you use fewer providers, remove each unused entry from `agents` and
   from every list under `routing`. Keep at least one agent on each route.
   Reviews need an eligible agent other than the PR author. Check the monthly
   costs, which feed the reports. Leave the three policies on `baseline`.
4. Set your Git commit identity, confirm push access to the game repository,
   then run `factory doctor` or `./scripts/doctor.sh`. For a Roblox game, also
   follow the [game setup guide](src/factory/adapters/roblox/template/README.md).

### Claude quota hook

`factory init` asks before installing the optional
[status line](https://code.claude.com/docs/en/statusline). Press Enter to
decline. Noninteractive setup skips it by default. Use
`factory init --install-statusline` to opt in explicitly or refresh the script.
`factory init --no-statusline` leaves Claude settings alone.

The installer copies [claude-statusline.sh](scripts/claude-statusline.sh) to
`~/.factory/` and adds `statusLine` to `~/.claude/settings.json` (or the
[configured Claude directory](https://code.claude.com/docs/en/env-vars) if
`CLAUDE_CONFIG_DIR` is set). It preserves unrelated settings and refuses to
replace a custom status line. To keep an existing status line, have its script
pass a copy of the same JSON input to the factory script and discard the
factory script's stdout. To disable the installed hook, remove its
`statusLine` entry from user settings.

The hook needs `python3` on Claude's PATH. It displays usage and atomically
saves only the supplied five-hour and weekly percentages and reset times in
`~/.factory/quota/claude.json`. Missing or invalid input leaves the previous
file and its timestamp unchanged. Start a Claude session and wait for a
response before checking for a new reading.

### Read the diagnostics

Doctor prints `PASS` or `FAIL` for each check. A required failure exits with
status 1. Run it again after correcting the indicated item.

| Check | What to inspect after a failure |
| --- | --- |
| Local state | Run `factory init` for missing files or migrations. Inspect YAML and permissions. Back up a damaged database before attempting repairs. |
| Git, uv, gh or tmux | Check PATH and versions. The tmux probe starts a short-lived detached session on its own socket. |
| GitHub auth | Run `gh auth status --active --hostname github.com`. Check network and sign-in. Repository and workflow permissions need separate verification. |
| Agent models and auth | Check placeholders and run `claude auth status` or `codex login status`. A successful login alone cannot confirm the billing plan or model entitlement. |
| Antigravity | Doctor uses one `agy usage` result for both account access and the configured quota group. Check the CLI version and output format. |
| Optional local sensors | An empty, stale Claude cache or absent Codex quota event can occur before first use. These failures alone allow exit 0. See [quota sensors](#quota-sensors). |

Doctor can contact GitHub and providers through their status commands. It
never sends a coding prompt, starts the daemon or writes a GitHub change.

## Creating a game

Preview the generated tree in an unused directory. The preview writes local
files only. It works without a config, GitHub login, Studio or cloud key.

```sh
uv run factory new-game test-obby --platform roblox --dry-run --output-dir /tmp
```

For live creation, prepare `~/.factory/config.yaml`, Git identity, and an
authenticated GitHub CLI with permission to create private repositories,
push workflows and apply branch protection. Choose a parent outside this
checkout and a fresh game name.

```sh
uv run factory new-game my-game --platform roblox --output-dir "$HOME/Github"
```

Live creation commits the template on `main`, pushes to a new private repo
under the authenticated account, requires status checks and CODEOWNERS
review, and bootstraps the queue labels. If GitHub refuses a step, inspect
the local and remote state before retrying. No existing folder is replaced.
Follow the [template setup guide](src/factory/adapters/roblox/template/README.md)
to configure the isolated test environment before approving work.
The coordinator's sample PR check builds a dry-run project with the template
action and tests its cloud client against offline responses. Live engine
testing runs only in the generated game's protected workflow.

## Operating the coordinator

Run one daemon per factory home, for one trusted game repository at a time.
Use an authenticated GitHub CLI and a local clone with a single GitHub.com
`origin` for both fetch and push. Live `new-game` sets up the queue labels.
For existing repositories, [bootstrap the labels](#github-client) once.
Start the foreground process
inside tmux to keep it running when you disconnect.

```sh
uv run factory run --repo /path/to/game --base main
# In another terminal, from the coordinator project
uv run factory status
uv run factory quota
uv run factory pause
uv run factory resume
uv run factory stop
```

**Running the daemon enables pushes and automatic merges.** The checkout
defaults to the current directory. Repeat `--required-check` for every required
check name in the game repository. These names are added to the adapter's
required checks. Roblox requires `game-checks` and `engine-tests`. If neither
the command nor an adapter names any checks, all observed runs must pass.
An empty set of runs always waits. Enable branch protection for
required checks and approvals on GitHub. The daemon waits for unresolved
change requests and leaves drafts alone. It does not require a separate
approval when there are no objections and the repository permits merging.

- Apply `agent-ready` and one `type:...` label to an open issue to approve it.
  Use `plan`, `feature`, `fix`, `review`, `polish` or `test` for the type.
  For a review task, identify the tracked target with `PR #42` or its GitHub
  URL in the title or body. This lets the scheduler exclude the author.
  Remove `agent-ready` to withdraw approval. A blocked issue gets one
  explanation and `needs-jonathan`. Remove that label and restore
  `agent-ready` to release the hold after resolving the problem.
- `pause` sets `~/.factory/PAUSE`. Workers can finish while polling is paused.
  `stop` also sets `STOP`, signals the factory workers directly and asks the
  foreground process to exit. After a stop, use `resume` and start `run` again.
- `status` and `quota` read the latest stored snapshot without launching CLIs.
  Times are UTC. See `~/.factory/logs/daemon.jsonl` for decisions. On restart
  the coordinator cancels detached work, requeues unfinished attempts and
  reconciles labels with SQLite. It can retry a pending PR write at the
  recorded commit without running the agent again.
- If a five-hour gauge delta is unavailable, the coordinator estimates a
  sample from the fraction of a five-hour window spent running. The baseline
  ignores these samples. Unknown resets use the configured backoff followed
  by one cheap probe.

Run `uv run pytest tests/e2e/test_daemon.py` to exercise the full loop with
two fake agents, real temporary Git repositories and a simulated GitHub.

## Metrics and weekly reports

Use the same `owner/repository` identifier as the game's GitHub origin. Record
hands-on minutes as a positive whole number. After publishing a game yourself,
run `mark-published` to stop the clock. It only records a local timestamp and
keeps the first value if repeated.

```sh
uv run factory log-time owner/my-game 15 "Playtested the tutorial"
uv run factory mark-published owner/my-game
uv run factory report
```

These commands use `~/.factory/factory.db` without requiring a running daemon,
provider login or configuration file. The all-time report prints Markdown.
Time notes, issue text, agent output and review comments stay out of reports.

**Run `uv run factory report --week` from the coordinator checkout to open a PR.**
It writes the current UTC ISO week to `reports/weekly/YYYY-WW.md`, pushes
the report alone on `reports/weekly/YYYY-WW` and opens or updates a PR against
`main`. An isolated Git index keeps the current branch and staged work intact.
Rerunning with identical content avoids a duplicate commit. The command
never merges the PR.

| Metric | Weekly interpretation |
| --- | --- |
| Quota usage | Finished attempts started this week, grouped by agent and job type. Only measured five-hour deltas enter the mean. |
| First-pass check rate | First completed check result for each PR opened this week. Pending PRs count in the denominator. Older records fall back to the first check or issue creation date. |
| Review rejection rate | Change requests divided by all reviews submitted this week. |
| Escaped bugs | Issues filed this week after a game merge with both `punch` and `escaped`. The daemon reads open and closed issues independently of approval for agent work. |
| Human minutes | Time entries logged this week. |
| Idea to publish | Publications recorded this week measured from the first plan, even in an earlier week. New unpublished plans show as pending. |
| Dollars per game | Each attempt started this week receives its share of the full month's subscription snapshot. The current month's shares can change as new attempts start. |

When multiple policy combinations have finished attempts, the report compares
their success rates, quota limits and measured usage. It uses the scheduler,
estimator and fixer recorded on each attempt, including mixed configurations.

## Configuration and storage

`load_config()` reads `~/.factory/config.yaml` and `Store()` opens
`~/.factory/factory.db`. The example uses a 30-minute freshness window and
three $20 monthly subscriptions. Before running a provider, replace its
`<model>` placeholders and verify its limit patterns. Older configurations
need the standalone `{model}` argument shown in the example commands.

The store expects timezone-aware timestamps and normalizes them to UTC.
Use one stable game identifier per repository. Each check record represents
the combined required checks for one PR run. A rerun needs a new ID.
First-pass rates include pending PRs in the denominator. Usage is unknown
when a reading is missing or a counter decreases. The daemon snapshots
`config.monthly_cost` for each UTC month to allocate it by attempt count.

## Policy selection

Each of `brain.scheduler`, `brain.estimator` and `brain.fixer` selects either
`baseline` or `human` independently. The example uses all three baselines.
The daemon retains the policies between polls and records all three
versions on each attempt.

| Baseline | Behavior |
| --- | --- |
| `RoundRobinScheduler` | Walks the queue in order and rotates through each configured route's available agents. It excludes self-reviews and respects free slots. |
| `GaugeOnlyEstimator` | Uses the latest five-hour gauge or assumes 50% remains. It ignores samples and quotes a fixed cost of one percentage point per attempt. |
| `SimpleFixer` | Requests one retry by the eligible author when enabled, then escalates. Quota interruptions requeue. Changes under `.github/` always escalate. |

The daemon applies backoff and probe rules, records the fix decision and
updates GitHub. The policies themselves do no GitHub writes.

The [human-owned files](src/factory/brain) start as stubs. Selecting one
uses it directly, so keep that component on `baseline` until its specs pass.
The estimator specs use the first cost sample to initialize each average.
The scheduler specs favor the earlier weekly reset at equal usage.

## Quota sensors

Import the sensors from `factory.sensors` and pass each one a loaded `Config`.
`read()` returns a `QuotaReading` with percentages **used**, or `None` when
no usable window is available. Missing windows stay unknown.

- `ClaudeStatuslineSensor` reads `~/.factory/quota/claude.json`. The file's
  modification time is the observation time. After `stale_after_minutes`,
  trust falls to 30% of its configured value. See the [hook](#claude-quota-hook).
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
GitHub.com. For example, to set up labels and read the queue, use

```python
from factory.config import load_config
from factory.github import GitHubClient

github = GitHubClient("owner/game")
github.bootstrap_labels(load_config())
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

The daemon calls the merge operation with the reviewed head SHA after
checks and review inspection. The client refuses protected `.github/` changes,
including renames, and blocks an incomplete file list or a revision change
during inspection.
Failures raise `GitHubError` without exposing raw CLI diagnostics. Inspect
remote state after a write timeout before retrying.

The [offline fixtures](tests/fixtures/github/README.md) need no GitHub login.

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
including in CI. Run the [policy specifications](tests/spec) separately with
`uv run pytest -m human`. They will fail with `NotImplementedError` until
the corresponding human-owned methods are implemented.

Read [AGENTS.md](AGENTS.md) before contributing. Keep each milestone in its own
pull request and wait for approval before starting the next one.
