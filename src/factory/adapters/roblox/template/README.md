# __GAME_NAME__

This repository starts with a Rojo project, a spawn, separate server and client
entry points, and a shared ModuleScript. No Studio session is required for CI.

## Local checks

Install [Rokit](https://github.com/rojo-rbx/rokit) and Python 3.12 or newer.
Inspect the tool pins, then run these commands from the repository root.

```sh
rokit install
python3 scripts/check.py
```

The first run downloads checksum-pinned engine type definitions and Selene's
standard library. The checks cover formatting, lint, a Rojo sourcemap, strict
Luau analysis, Lune unit tests and a build into `test.rbxl`. Add pure module
tests to `tests/unit/run.luau` and engine assertions to `tests/engine/run.luau`.
An engine task can require modules and inspect the data model. It does not run
physics or ordinary startup scripts.

## Private test setup

1. Create an isolated private test universe and place in Creator Dashboard.
   Keep it separate from live data. Never use a production place or key.
2. Create a dedicated API key limited to that universe. Grant
   `universe-places:write` for save-only revisions and
   `universe.place.luau-execution-session:write` and
   `universe.place.luau-execution-session:read` for tests. Exclude publish access.
3. In the GitHub repository, create a protected environment named `test-place`.
   Restrict access to trusted changes and require reviewer approval for workflow
   edits before releasing secrets. Set environment variables
   `ROBLOX_TEST_UNIVERSE_ID` and `ROBLOX_TEST_PLACE_ID`. Store the key only in
   the environment secret `ROBLOX_TEST_API_KEY`.
4. Confirm branch protection requires `game-checks`, `engine-tests` and
   CODEOWNERS review for protected files. In a dry-run preview replace
   `@game-owner` with the account that owns verification before use.
5. Open a sample PR. Verify the new test revision stays unpublished and the
   engine task returns the success marker. Missing configuration fails the
   engine check. Never disable that check to merge a change.

The build job has no cloud key. A fresh runner uses the base branch's Python
helper with only the built place and test task from the candidate. Keep the
test universe isolated even for trusted PRs. A task can access universe data.

The cloud helper adapts the [Roblox CI demo](https://github.com/Roblox/place-ci-cd-demo)
under its [MIT license](scripts/ROBLOX-DEMO-LICENSE.txt). See the
[save-only API](https://create.roblox.com/docs/cloud/guides/usage-place-publishing)
and [Luau execution reference](https://create.roblox.com/docs/cloud/reference/features/luau-execution).
Verify both APIs and permissions on the private test universe before relying on CI.
