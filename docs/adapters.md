# Platform adapters

An adapter supplies a project template, local checks, required CI names and
one-time setup instructions. The core owns scheduling, Git, GitHub, metrics
and merge decisions. The only shipped platform is
[Roblox](../src/factory/adapters/roblox/adapter.py).

## How selection works

`factory new-game NAME --platform roblox --dry-run` loads the packaged
adapter, creates a new directory and writes `roblox` to `.factory-platform`.
Use `--output-dir` to choose an existing parent. The preview has no remote
and uses the placeholder `@game-owner` in CODEOWNERS. For a live project use
a fresh name and omit `--dry-run`. The live path initializes Git, pushes the
template to a private repository, protects `main` and creates queue labels.
Review any partial setup before retrying.

At startup `factory run --repo PATH` reads the marker in that checkout.
[Discovery](../src/factory/adapters/base.py) accepts only packaged adapter
names. An unknown name or symlink marker fails startup. A repository without
a marker uses the generic path without platform checks. Protect the marker
and verify its contents before running the daemon.

## Implement the contract

1. Choose a name matching `[a-z][a-z0-9_]*`. Under
   `src/factory/adapters/<name>/` add `__init__.py`, `adapter.py` and a
   `template/` directory. Export an instance named `adapter` from
   `adapter.py` conforming to [PlatformAdapter](../src/factory/interfaces.py).
   The loader imports this module from the installed coordinator. No
   registration in the CLI or game-supplied Python plugin is needed.
2. Set `name` to the package name. In `template_dir()` return a path
   relative to the installed module, such as
   `Path(__file__).with_name("template")`. Include source, test fixtures,
   tool pins, ignore rules, agent instructions, CI and a setup README.
   [Rendering](../src/factory/new_game.py) copies regular files and modes,
   replaces literal `__GAME_NAME__` and `__GAME_OWNER__` tokens and rejects
   symlinks. Include the leading `@` outside the owner token for CODEOWNERS.
3. Implement `local_checks(repo: Path) -> list[CheckResult]`. Use the
   supplied worktree as the working directory. Return named results with
   `passed` and short, safe failure details. Run fixed commands with bounded
   timeouts and a minimal environment. Ignore generated outputs in Git.
   Empty results, failures, a changed commit or a dirty tree prevent the
   push and trigger escalation.
4. Return stable, nonempty job names from `required_ci_checks()`. Match the
   actual check runs on the PR head. The live scaffolder configures branch
   protection from this list. The daemon adds any names specified with
   `--required-check`. Missing checks wait indefinitely. Coordinate any
   rename with both the workflow and repository protection.
5. Return text from `setup_instructions(game: str)` listing dependencies,
   isolated test resources and where a human should configure permissions.
   Keep credentials outside templates, prompts and logs. The method also runs
   during previews. It must have no side effects.

## Roblox verification

The [template guide](../src/factory/adapters/roblox/template/README.md)
covers Rokit installation, tool versions, private test resources and the
GitHub `test-place` environment. Inspect the pins and run `rokit install`
and `python3 scripts/check.py` in the generated game before assigning work.

| Stage | What runs |
| --- | --- |
| Local and `game-checks` | StyLua, Selene, Rojo sourcemap generation, Luau analysis, Lune unit tests and the Rojo build. The first run needs access to tool dependencies and checksum-pinned type definitions. |
| `engine-tests` | A separate runner uses the base revision's helper and the candidate build and test task. It checks an unpublished revision in a dedicated private test place. |

Restrict the environment to trusted changes and the key to the test universe.
Keep publish access disabled. A missing environment or failed engine test
blocks verification. Review changes to workflows, the marker, scripts and
tool pins through CODEOWNERS. The cloud task can inspect the data model and
require modules. Human playtesting still covers physics and normal gameplay.

## Verify an adapter

From the coordinator checkout, exercise the existing offline examples with

```sh
uv run pytest tests/unit/test_adapter.py tests/unit/test_new_game.py tests/unit/test_cloud_runner.py
uv run factory new-game test-obby --platform roblox --dry-run --output-dir /tmp
```

Use a fresh destination each time. For another platform add fixture tests for
discovery, template substitution, missing tools, check failures and the exact
CI names. Build the wheel and verify the template includes hidden CI files.
Run the generated checks on a sample PR in a private test repository before
enabling the daemon. Keep all platform commands and API clients inside the
adapter. The daemon must never perform publishing, asset upload or purchases.
