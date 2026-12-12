# roblox-factory

A local coordinator for coding agents. The design uses GitHub issues as a queue
and pull request checks to verify work. Platform-specific code lives in adapters.

Milestone 2 adds the shared records and protocols, configuration validation
and SQLite storage. The daemon, CLI and platform template are planned in
[CODEX_BUILD.md](CODEX_BUILD.md).

## Development

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use
Python 3.12 or newer. From the repository root, run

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
three $20 monthly subscriptions. Model names and example limit patterns need
verification before the runner milestone.

The store expects timezone-aware timestamps and normalizes them to UTC.
Use one stable game identifier per repository. Each check record represents
the combined required checks for one PR run. A rerun needs a new ID.
First-pass rates include pending PRs in the denominator. Usage is unknown
when a reading is missing or a counter decreases. Record the monthly cost
from `config.monthly_cost` for each UTC month to allocate it by attempt count.
