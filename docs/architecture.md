# How the coordinator runs a job

One foreground Python process coordinates one trusted GitHub.com game clone.
A file lock under `~/.factory/` prevents two processes from using the same
local state. The game and the coordinator have separate repositories. The
game owns its issue queue, PRs and CI. The coordinator owns local history and
the weekly report PRs.

```mermaid
flowchart LR
    Issues[GitHub issues and labels] <--> Poll[Daemon poll]
    Poll <--> Store[(SQLite)]
    Sensors[Quota sensors] --> Store
    Store --> Roster[Agent availability]
    Roster --> Schedule[Estimator and scheduler]
    Poll --> Schedule
    Schedule --> Worker[tmux worker in Git worktree]
    Worker --> Local[Commit and adapter checks]
    Local --> PR[Game PR]
    PR --> Checks[Actions and reviews]
    Checks --> Poll
    Poll --> Fix[Fix policy]
    Fix --> Schedule
    Fix --> Hold[Human review]
    Poll --> Merge[Merge checked revision]
    Store --> Report[Local metrics and weekly PR]
```

## From approval to merge

1. **Read the queue.** [IssueQueue](../src/factory/queue.py) reads open
   `agent-ready` issues in creation order and revisits tracked jobs that
   disappeared from the queue. Closing an issue, withdrawing approval or
   applying `needs-jonathan` stops further assignment. The next successful
   reconciliation also cancels active work that has lost approval. A failed
   queue read yields no new assignments for that poll.
2. **Build the roster.** [The daemon](../src/factory/daemon.py) samples
   configured sensors, snapshots subscription cost and combines the latest
   readings with unfinished attempts and backoff state. It records playtest
   issues separately, including closed issues labeled `punch` and `escaped`.
3. **Schedule.** A job needs exactly one supported `type:` label. Its
   [route](../config.example.yaml) specifies eligible agents and a model
   tier. The scheduler observes available slots and excludes the tracked
   PR's author on review jobs. The daemon rechecks issue approval and labels
   before launch. It records the job, attempt ID, selected tier, initial
   quota and policy versions in SQLite.
4. **Execute.** [Worktrees](../src/factory/worktrees.py) fetches the remote
   base for a new `agent/<issue>-<slug>` branch and resumes that branch for
   subsequent work. [Runners](../src/factory/runners/base.py) pass the
   rendered stage prompt as a single argument and start a dedicated tmux
   server for each attempt. The worker enforces its deadline independently
   of polling. It captures output, redacts recognized credentials, scans for
   configured limit patterns and hands back a terminal result.
5. **Verify before pushing.** Success requires a new clean descendant commit
   with a nonempty diff outside protected paths. A configured [adapter](adapters.md)
   must return a nonempty set of successful local checks. The daemon verifies
   the same commit again after checks and records its SHA before pushing.
   On a later poll the queue pushes that exact commit without force and
   opens or updates the job PR. A pending delivery can be retried without
   rerunning the agent.
6. **Inspect the PR.** [Pull inspection](../src/factory/pulls.py) matches
   repository, branches and head SHA, checks the complete file list including
   renames and leaves drafts alone. All named checks must be present and
   successful. With no names configured, every observed check must succeed.
   An empty set waits. A change request stays open until superseded by a
   later decision from the same reviewer. A request on an older commit holds
   the PR for re-review.
7. **Act on the result.** Failed checks or current change requests give the
   fixer redacted evidence. It can retry, requeue or escalate. For a ready PR,
   the coordinator checks approval again and the [GitHub client](../src/factory/github.py)
   guards the merge with the expected revision. GitHub branch protection
   remains authoritative. The daemon never merges changes under `.github/`.

## Job identity and recovery

The durable job key is the game origin (`owner/repository`) plus issue number.
Each execution gets its own attempt ID. GitHub labels carry approval and
visible progress. SQLite retains exact revisions, retry history, events and
measurements that labels cannot reconstruct.

| State or signal | Operator-visible effect |
| --- | --- |
| Queued or requeued | An approved job can be picked up when a slot opens. |
| Assigned, running or fixing | `factory:assigned:<agent>`, `factory:running` and, during a fix, `factory:fixing:<n>` track progress. |
| PR open, checking or reviewing | The daemon polls the recorded PR and persists completed check sets and reviews. |
| Escalated | The coordinator posts a reason, sets `needs-jonathan` and removes approval. Resolve the problem, remove the hold and restore `agent-ready`. |
| Merged | Merge time is recorded and active queue labels are cleared. |

After interruption the daemon cancels orphan workers, marks unfinished
attempts cancelled and requeues their jobs. It reconciles labels on later
polls. Preserve the database and worktrees while investigating a failure.
Inspect `~/.factory/logs/daemon.jsonl` by issue and
`~/.factory/logs/attempts/<id>.log` by attempt. Keep logs local.

`factory pause` suspends polling and assignment while workers retain their
deadlines. `factory stop` also requests cancellation and exits the foreground
loop. Use `factory resume` to clear both control files, then restart
`factory run` if it exited. Restart after editing config.

## Quota and policies

Sensors return usage percentages and UTC observation/reset times. A failed
sensor contributes no new sample. Limit errors requeue work and block the
agent until a known future reset or the configured backoff deadline. After
an unknown reset a cheap probe is required. A limit during a fix does not
consume a completed fix. Attempts without a usable five-hour delta supply a
duration estimate to the estimator. Reports separate measured usage from
estimates.

The [policy factory](../src/factory/policies.py) constructs one scheduler,
estimator and fixer per daemon. The default baselines rotate eligible agents,
use the five-hour gauge with a 50% fallback and allow one retry by the
eligible author. Each policy can switch independently. Keep the
[human-owned implementations](../src/factory/brain) on the baseline setting
until their [specifications](../tests/spec) pass. Each attempt records the
actual combination for [reporting](../README.md#metrics-and-weekly-reports).

## Boundaries

Use trusted checkouts and subscription logins. A worktree separates files
but provides no process sandbox. Agent workers inherit a limited environment
and the CLI's permission controls still matter. The coordinator does not
publish, upload assets or spend money. Platform-specific engine verification
belongs to the game's protected workflow. Report PRs target the coordinator
repository and require a human merge.
