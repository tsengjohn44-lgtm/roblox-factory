# roblox-factory

A local coordinator for coding agents. The design uses GitHub issues as a queue
and pull request checks to verify work. Platform-specific code lives in adapters.

Milestone 1 sets up the Python package and continuous integration. The daemon,
CLI and game template are planned in [CODEX_BUILD.md](CODEX_BUILD.md).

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
