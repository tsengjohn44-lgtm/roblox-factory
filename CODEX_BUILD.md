# CODEX_BUILD.md: build spec for `roblox-factory`

> **For Codex.** This file is the complete spec for building this repository. Read all of it before writing code. Build one milestone per pull request, in order. Stop after each milestone and wait for Jonathan's approval before starting the next.
>
> **For Jonathan.** Put this file, `docs/RBFRSopen.md` and `docs/RBFRSclose.md` in the root of an empty private repo, then run:
> `codex "Read CODEX_BUILD.md and complete Milestone 1 only."`

---

## 1. What this repo is

An **autonomous engineering pipeline** that turns an approved spec into tested, merged code using AI coding agents from three vendors (Claude Code, Codex, Antigravity), coordinated by a program that runs on Jonathan's Mac.

The first platform it builds for is Roblox games (obbies, tycoons, simulators). The core knows nothing about Roblox: platforms plug in as **adapters**, so the same pipeline can later build ROS2 robotics code or games for other platforms.

The system's three distinctive parts:

1. **Verification without AI tokens.** Agents never open Roblox Studio. Their work is checked by linting, type checking, unit tests and engine tests in Roblox's cloud, all run by GitHub Actions. (Full design: `docs/RBFRSclose.md`.)
2. **A quota-aware scheduler** that spreads work across three $20 subscriptions, each with its own 5-hour and weekly limits, using unreliable quota readings fused with a learned cost model.
3. **An auto-fix loop** that sends failed checks and requested changes back to agents, with a retry limit and escalation to Jonathan.

Every task is measured, so the system's performance can be reported with real numbers.

---

## 2. Decisions already made (do not change without asking)

| Area | Decision |
| --- | --- |
| Visibility | Private repo. May go public later, so write it as if strangers will read it: no personal data, no secrets |
| Core language | Python 3.12+, managed with `uv`; `ruff` for lint and format, `pytest` for tests |
| Coordinator location | A daemon on Jonathan's Mac (laptop now, Mac mini later). GitHub holds the task queue (Issues + labels) and runs checks (Actions). Cloud agents are optional extra capacity |
| Agents | Claude Code (Claude Pro), Codex CLI (ChatGPT Plus), Antigravity CLI `agy` (Google AI Pro). Subscriptions only, never API keys for these |
| Quota handling | Proactive gauges + reactive failover + a learned per-task cost estimate, fused (§6.3) |
| Model tiers | Cheap or fast model for routine jobs; strong model for planning and review |
| Auto-fix triggers | Failed checks on an agent's PR, and reviewer "changes requested". Max 2 attempts; attempt 2 goes to a different agent; then escalate |
| Live-game error reports | Not in v1 |
| Metrics | All seven in §6.6, stored in SQLite on the coordinator machine, weekly summary committed to this repo |
| Platforms | Adapter pattern. v1 ships the `roblox` adapter only. `ros2` comes after the first Roblox game ships |
| Games | Each game lives in its own private repo, created from a platform template |
| Who writes what | Codex builds the plumbing. **Jonathan writes the decision-making core by hand** (§3) |

---

## 3. Ownership: what Codex builds vs what Jonathan writes

Jonathan writes three modules himself. They're the system's "brain" and the part he'll defend in interviews. For these, Codex writes **only**:

- the interface (Protocol or abstract class, with full docstrings),
- a file with `raise NotImplementedError` bodies and a header comment `# HUMAN-OWNED: Jonathan implements this. Codex: do not implement.`,
- a **spec test file** that defines the expected behavior, with every test marked `@pytest.mark.human`,
- a simple **baseline implementation** in a separate file, so the system runs end-to-end before Jonathan's version exists.

| Module | Human-owned file | Baseline Codex writes |
| --- | --- | --- |
| Scheduler policy | `src/factory/brain/scheduler.py` | `src/factory/baseline/round_robin.py`: next idle agent that can do the job's role |
| Cost estimator + quota fusion | `src/factory/brain/estimator.py` | `src/factory/baseline/gauge_only.py`: trusts the latest gauge reading, else assumes 50% left |
| Auto-fix policy | `src/factory/brain/fixer.py` | `src/factory/baseline/simple_fixer.py`: retry once with the same agent, then escalate |

`config.yaml` picks which implementation runs (`brain.scheduler: baseline | human`). Metrics record which one was active, so Jonathan's versions can be compared against the baselines. CI runs `pytest -m "not human"` until Jonathan flips a flag in `pyproject.toml`.

**Codex must never fill in a HUMAN-OWNED file.** If a milestone seems to need it, use the baseline and say so in the PR description.

---

## 4. Architecture

```
                ┌───────────────────────── GitHub ─────────────────────────┐
                │  Issues + labels = job queue   PRs   Actions = checks    │
                └───────▲───────────────────────────┬──────────────────────┘
                        │ gh CLI                    │ check results, reviews
┌───────────────────────┴───────────────────────────▼──────────────────────┐
│ factory daemon (Python, on the Mac)                                       │
│                                                                           │
│  poller ──► job store (SQLite) ──► scheduler* ──► runner ──► agent CLI    │
│                 ▲                     ▲               │      (in tmux,    │
│                 │                     │               │       own git     │
│            metrics store       estimator* ◄── quota sensors  worktree)   │
│                 ▲                     ▲                                   │
│                 └──── fixer* ◄── check / review events                    │
│                                                                           │
│  platform adapter (roblox): template, build, local checks, CI files       │
└───────────────────────────────────────────────────────────────────────────┘
  * = human-owned module (baseline used until Jonathan's version is on)
```

### 4.1 Job lifecycle

A job is one GitHub Issue. Labels are the source of truth for state, so the system survives restarts. The SQLite store mirrors state for metrics.

```
queued ──► assigned ──► running ──► pr_open ──► checking ──► reviewing ──► merged
                           │                       │             │
                           │ limit hit             │ fail        │ changes requested
                           ▼                       ▼             ▼
                      requeued (handoff)       fixing (attempt 1, then 2)
                                                   │ still failing
                                                   ▼
                                             escalated (needs-jonathan)
```

| Label | Meaning |
| --- | --- |
| `agent-ready` | Jonathan approved it for agents (job enters `queued`) |
| `factory:assigned:<agent>` | Scheduler picked an agent |
| `factory:running` | Agent working |
| `factory:fixing:<n>` | Auto-fix attempt n |
| `needs-jonathan` | Escalated or blocked on a human decision |
| `type:<plan|feature|fix|review|polish|test>` | Job type, used for model tier and cost estimates |
| `punch`, `must-fix`, `nice-to-have` | Human labels from playtests |

### 4.2 Roles and default routing

| Job type | Tier | Eligible agents (first = preferred) |
| --- | --- | --- |
| `plan` | strong | claude |
| `feature` | standard | claude, codex |
| `fix` | cheap | codex, claude, agy |
| `review` | strong | codex, claude (never the PR's author) |
| `polish` (art, copy) | standard | agy, codex |
| `test` | cheap | codex, claude |

Routing lives in `config.yaml`, not in code.

---

## 5. Repository layout

```
roblox-factory/
├── CODEX_BUILD.md                this spec
├── README.md
├── AGENTS.md                     rules for agents working on THIS repo (§9)
├── pyproject.toml                uv, ruff, pytest config, markers
├── config.example.yaml           copied to ~/.factory/config.yaml by `factory init`
├── .github/
│   ├── CODEOWNERS                /.github/ owned by Jonathan
│   └── workflows/ci.yml          ruff + pytest -m "not human"
├── docs/
│   ├── RBFRSopen.md              Studio-open plan (reference, MCP fallback)
│   ├── RBFRSclose.md             Studio-closed plan (the design the roblox adapter follows)
│   ├── architecture.md           expanded §4, kept current
│   └── adapters.md               how to write a new platform adapter
├── src/factory/
│   ├── __init__.py
│   ├── cli.py                    `factory` command (§7)
│   ├── config.py                 load + validate config (pydantic)
│   ├── models.py                 dataclasses: Job, Attempt, AgentSpec, QuotaReading, CostSample...
│   ├── interfaces.py             Protocols: Scheduler, Estimator, Fixer, QuotaSensor, AgentRunner, PlatformAdapter
│   ├── daemon.py                 main loop (§6.1)
│   ├── github.py                 gh CLI wrapper: issues, labels, PRs, checks, reviews, comments
│   ├── worktrees.py              one git worktree per job
│   ├── store.py                  SQLite access + migrations
│   ├── metrics.py                metric views + weekly report
│   ├── sensors/
│   │   ├── claude_statusline.py
│   │   ├── codex_sessions.py
│   │   └── agy_usage.py
│   ├── runners/
│   │   ├── base.py               subprocess in tmux, timeout, log capture, limit-error detection
│   │   ├── claude.py
│   │   ├── codex.py
│   │   ├── agy.py
│   │   └── fake.py               scripted fake agent for tests
│   ├── brain/                    HUMAN-OWNED stubs (§3)
│   │   ├── scheduler.py
│   │   ├── estimator.py
│   │   └── fixer.py
│   ├── baseline/
│   │   ├── round_robin.py
│   │   ├── gauge_only.py
│   │   └── simple_fixer.py
│   └── adapters/
│       ├── base.py
│       └── roblox/
│           ├── adapter.py
│           └── template/         the game template from docs/RBFRSclose.md (Phase 3–5)
├── prompts/                      stage prompts, one file each (§8)
├── scripts/
│   ├── bootstrap.sh
│   ├── doctor.sh
│   ├── claude-statusline.sh      writes Claude quota JSON to ~/.factory/quota/claude.json
│   └── roblox-cloud-test.py      Open Cloud upload + Luau Execution (adapt Roblox/place-ci-cd-demo)
├── tests/
│   ├── fixtures/                 sample sensor outputs, gh JSON, agent logs
│   ├── unit/
│   ├── spec/                     @pytest.mark.human spec tests for brain/
│   └── e2e/                      full loop with FakeAgent + fake GitHub
└── reports/weekly/               committed weekly metric summaries
```

---

## 6. Behavior specs

### 6.1 Daemon loop (`factory run`)

Every `poll_seconds` (default 60):

1. If `~/.factory/PAUSE` exists, sleep and skip.
2. Sync GitHub → store: new `agent-ready` issues, PR check results, review states.
3. Read every quota sensor; store readings.
4. For each finished check or review event, ask the **fixer** what to do.
5. Ask the **scheduler** for assignments, given queued jobs, idle agents and estimator output.
6. Start runners for assignments (max one job per agent; max `max_parallel_jobs` total, default 2).
7. Reap finished runners: record attempt metrics, detect limit errors, open or update PRs.
8. Log one structured line per decision to `~/.factory/logs/daemon.jsonl`.

Must survive restart: on start, rebuild state from GitHub labels + store, and mark orphaned `running` jobs as `requeued`.

### 6.2 Quota sensors

All sensors implement `read() -> QuotaReading | None` and **never raise**. A parse failure returns `None` and logs a warning. Formats change without notice; every parser is tolerant and covered by fixture tests.

```python
@dataclass
class QuotaReading:
    agent: str                    # "claude" | "codex" | "agy"
    used_pct_5h: float | None     # 0-100
    used_pct_week: float | None
    resets_at_5h: datetime | None
    resets_at_week: datetime | None
    observed_at: datetime
    source: str                   # which sensor
    trust: float                  # 0-1, from config (sensor reliability)
```

| Sensor | Source | Default trust | Notes |
| --- | --- | --- | --- |
| `claude_statusline` | `~/.factory/quota/claude.json`, written by `scripts/claude-statusline.sh` from Claude Code's statusline JSON (`rate_limits.five_hour.used_percentage`, `rate_limits.seven_day.used_percentage`, `resets_at`) | 0.9 | Only fresh while a Claude Code session is open. Stale after `stale_after_minutes` → trust × 0.3 |
| `codex_sessions` | Newest `rate_limits` entry in Codex's local session JSONL files (`~/.codex/sessions/`) | 0.6 | Unofficial; verify path and fields against a real file, and keep fixtures |
| `agy_usage` | Output of `agy usage` (Antigravity CLI ≥ 1.5.22) | 0.3 | Known to show stale numbers until the CLI relaunches |

### 6.3 Estimator (HUMAN-OWNED) — spec for the tests

The estimator answers: *how much quota does agent `a` have left, and how much will job type `j` cost?*

**Cost model:** each finished attempt yields a cost sample $c$ = the change in `used_pct_5h` across the attempt (when readable), else a duration-based proxy. Keep an exponential moving average per (agent, job type):

$$
\hat{c}_{a,j} \leftarrow \alpha\, c + (1-\alpha)\,\hat{c}_{a,j}, \qquad \alpha = 0.3
$$

**Fused remaining quota** for agent $a$ (5-hour window):

$$
\hat{r}_a = w\, r^{\text{gauge}}_a + (1-w)\left(r^{\text{last}}_a - \sum_{k \in \text{since last reading}} \hat{c}_{a,j_k}\right), \qquad w = \text{trust} \times \text{freshness}
$$

where $r^{\text{gauge}}_a = 100 - \text{used\_pct\_5h}$, and freshness decays from 1 to 0 over `stale_after_minutes`.

**Hard override:** a detected limit error sets $\hat{r}_a = 0$ until `resets_at` (if known) or `default_backoff_minutes` (default 60, then probe with one cheap job).

Spec tests must cover: no readings at all, a fresh high-trust reading, a stale reading, conflicting gauge and estimate, limit-error override, and reset after `resets_at`.

### 6.4 Scheduler (HUMAN-OWNED) — spec for the tests

Input: queued jobs, agent states, estimator. Output: a list of `(job, agent, model_tier)` assignments.

Required behavior:

- Only eligible agents for the job type (§4.2); never assign a review to the PR's author.
- Don't assign if $\hat{r}_a < \hat{c}_{a,j} \times$ `safety_margin` (default 1.5).
- Prefer the agent whose weekly quota is least used relative to time left in its week (spread usage evenly).
- `must-fix` before `nice-to-have`; then oldest first.
- Never more than one job per agent at a time.

Spec tests must cover each rule, plus "all agents exhausted → no assignments, and the next reset time is logged".

### 6.5 Fixer (HUMAN-OWNED) — spec for the tests

Triggers: a required check fails on an agent's PR, or a review requests changes.

- Attempt 1: same agent, with the failure log or review comments attached to the prompt (`prompts/fix-from-failure.md`).
- Attempt 2: a **different** eligible agent, with both earlier logs.
- After `max_fix_attempts` (default 2): add `needs-jonathan`, post one comment summarizing what was tried, and stop.
- A limit error during a fix doesn't count as an attempt; the job is requeued.
- Never fix a PR that changes `.github/`; escalate immediately.

### 6.6 Metrics

SQLite tables (in `~/.factory/factory.db`): `jobs`, `attempts`, `quota_readings`, `checks`, `reviews`, `human_time`, `brain_versions`. Each attempt records agent, model tier, job type, start/end time, quota before/after, outcome and which brain implementation was active.

The seven metrics, as SQL views and in `factory report`:

| # | Metric | Definition |
| --- | --- | --- |
| 1 | Usage per task | Quota % consumed per attempt, by agent and job type |
| 2 | First-pass check rate | PRs whose first check run passed ÷ all agent PRs |
| 3 | Review rejection rate | Reviews requesting changes ÷ all reviews |
| 4 | Escaped bugs | `punch` issues filed after a merge that tests should have caught (Jonathan tags them `escaped`) |
| 5 | Human minutes per game | Sum of `factory log-time` entries |
| 6 | Idea-to-publish time | First `plan` job created → Jonathan runs `factory mark-published <game>` |
| 7 | Dollars per game | (Sum of monthly subscription costs from config) × share of that month's attempts spent on the game |

Weekly: `factory report --week` writes `reports/weekly/YYYY-WW.md` and opens a PR. Reports include baseline vs human-brain comparisons when both have data.

### 6.7 Agent runners

Each runner:

- creates a git worktree for the job's branch (`agent/<issue#>-<slug>`) in the game repo,
- renders the stage prompt from `prompts/` plus the job's issue body,
- runs the agent CLI non-interactively inside a named tmux window, with a timeout (default 45 min),
- captures stdout and stderr to `~/.factory/logs/attempts/<id>.log`,
- detects limit errors with regex patterns from `config.yaml` (messages change, so never hard-code them),
- on success, pushes the branch and opens or updates the PR with `gh`.

Default commands are in `config.example.yaml`; **verify each flag against the installed CLI's `--help` before relying on it**:

```yaml
agents:
  claude: { cmd: ["claude", "-p", "{prompt}"], tiers: { strong: "<model>", standard: "<model>", cheap: "<model>" } }
  codex:  { cmd: ["codex", "exec", "{prompt}"], tiers: { strong: "<model>", standard: "<model>", cheap: "<model>" } }
  agy:    { cmd: ["agy", "-p", "{prompt}"],     tiers: { strong: "<model>", standard: "<model>", cheap: "<model>" } }
```

Model names are left as placeholders for Jonathan to fill in from each tool's current model list.

### 6.8 Platform adapter interface

```python
class PlatformAdapter(Protocol):
    name: str                                            # "roblox"
    def template_dir(self) -> Path: ...                  # copied by `factory new-game`
    def local_checks(self, repo: Path) -> list[CheckResult]: ...   # run before an agent pushes
    def required_ci_checks(self) -> list[str]: ...       # names the fixer watches
    def setup_instructions(self, game: str) -> str: ...  # one-time human steps (test place, secrets)
```

The `roblox` adapter follows `docs/RBFRSclose.md`: Rojo layout, Rokit-pinned tools (rojo, lune, selene, StyLua, luau-lsp), Lune unit tests, cloud engine tests through Open Cloud Luau Execution, `CODEOWNERS` on `.github/`, and branch protection. The adapter must not mention Roblox outside `adapters/roblox/`.

### 6.9 Safety rules (enforced in code, not just prompts)

- The daemon never merges a PR that changes `.github/`; it escalates.
- The daemon never runs publish, upload or purchase commands for any platform.
- No secrets in the repo, logs or prompts. Logs redact anything that looks like a key or token.
- `factory pause` stops new assignments immediately; `factory stop` also kills running agent windows.
- Each agent runs only inside its job's worktree.

---

## 7. CLI

| Command | Does |
| --- | --- |
| `factory init` | Creates `~/.factory/` (config, db, logs, quota cache), installs the Claude statusline hook (asks first) |
| `factory doctor` | Checks tools, auth, sensors, tmux, gh; prints pass or fail per item |
| `factory new-game <name> --platform roblox` | Creates the game repo from the adapter template, private, with labels and branch protection; prints `setup_instructions` |
| `factory run` | Starts the daemon in the foreground (run it inside tmux) |
| `factory status` | Jobs by state, agents and their fused quota, next resets |
| `factory quota` | Raw sensor readings vs fused estimates, side by side |
| `factory pause` / `resume` / `stop` | Kill switch |
| `factory log-time <game> <minutes> [note]` | Records Jonathan's hands-on time |
| `factory mark-published <game>` | Stops the idea-to-publish clock |
| `factory report [--week]` | Prints metrics; `--week` writes the weekly report PR |

---

## 8. Prompts (`prompts/`)

One markdown file per stage, each under one page, each ending with *"Update docs/status.md before you stop."*: `plan.md`, `feature.md`, `fix-from-failure.md`, `review.md`, `polish.md`, `test.md`, `trend-scout.md`. Variables use `{issue_title}`, `{issue_body}`, `{failure_log}`, `{review_comments}`, `{repo_rules}`. Base their content on the prompt table in `docs/RBFRSclose.md` (Phase 5).

---

## 9. `AGENTS.md` for this repo (Codex creates it in Milestone 1)

```markdown
# Rules for agents working on roblox-factory
- Read CODEX_BUILD.md first. Build only the milestone you were asked for.
- Never implement files marked HUMAN-OWNED. Write interfaces, stubs, baselines and spec tests only.
- Every module gets unit tests. Use fixtures for anything external (CLIs, files, GitHub).
- No network calls in tests. No real agent CLIs in tests; use runners/fake.py.
- If a CLI flag, file format or API detail is not confirmed, write it as a config value or fixture, mark it `# VERIFY:`, and list it in the PR description.
- ruff clean, pytest green (-m "not human") before opening a PR.
- Never touch .github/ without saying so in the PR title.
```

---

## 10. Milestones (one PR each)

| # | Milestone | Done when |
| --- | --- | --- |
| M1 | **Skeleton:** `pyproject.toml` (uv), package layout, ruff, pytest with the `human` marker, CI workflow, README stub, AGENTS.md, CODEOWNERS | `uv run pytest` and `uv run ruff check` pass locally and in CI |
| M2 | **Models, interfaces, config, store:** dataclasses, Protocols, pydantic config, SQLite schema + migrations, metric views | Unit tests cover config validation and store round-trips |
| M3 | **Quota sensors** with fixtures for normal, missing, malformed and stale input | Each sensor returns a valid reading or `None`, never raises |
| M4 | **Runners + worktrees:** tmux runner, timeouts, log capture, limit-error detection, FakeAgent | e2e test: FakeAgent completes a job in a temp repo and the branch has its commit |
| M5 | **GitHub client:** gh wrapper for issues, labels, PRs, checks, reviews; label bootstrap | Unit tests against recorded gh JSON fixtures |
| M6 | **Brain stubs + baselines + spec tests** (§3, §6.3–6.5) | Baselines pass their own tests; `tests/spec/` exists and is skipped in CI |
| M7 | **Daemon + CLI:** loop, restart recovery, pause/stop, status, quota | e2e: two fake agents, one fake limit error, one failed check → fix attempt → merge, all with baselines |
| M8 | **Roblox adapter + template + `new-game`:** template per `docs/RBFRSclose.md`, `roblox-cloud-test.py` adapted from Roblox/place-ci-cd-demo (endpoints marked `# VERIFY:`) | `factory new-game test-obby --platform roblox --dry-run` produces a correct tree; template's own CI passes on a sample PR |
| M9 | **Metrics + reports:** the seven views, `factory report`, weekly report PR | Report renders from a seeded test database |
| M10 | **Setup + docs:** `bootstrap.sh`, `doctor.sh`, `claude-statusline.sh`, `docs/architecture.md`, `docs/adapters.md`, full README | Fresh-clone install on a clean macOS user passes `factory doctor` |

After M10, Jonathan implements `brain/` until `pytest -m human` passes, then switches `config.yaml` to `human`.

---

## 11. Not in v1 (do not build)

- `ros2` adapter (next, after the first Roblox game ships)
- Live-game error reports from players
- Web dashboard (data is already in SQLite)
- Running the daemon in the cloud
- Any publishing, uploading or spending

---

## 12. Facts to verify, not guess

List these in the PR where each first comes up:

- Non-interactive flags and model-selection flags for `claude`, `codex` and `agy`
- Claude Code statusline JSON field names on the installed version
- Codex session log location and the shape of its `rate_limits` entries
- `agy usage` output format
- Roblox Open Cloud endpoints and scopes for place publishing and Luau Execution
- The limit-error messages each CLI prints when quota runs out
