"""Roblox toolchain and owner setup for a private test experience."""

from pathlib import Path

from ...models import CheckResult
from .template.scripts.check import checks


class RobloxAdapter:
    name = "roblox"

    def template_dir(self) -> Path:
        return Path(__file__).with_name("template")

    def local_checks(self, repo: Path) -> list[CheckResult]:
        return [
            CheckResult(name, passed, "" if passed else "Run python3 scripts/check.py for details.")
            for name, passed in checks(repo)
        ]

    def required_ci_checks(self) -> list[str]:
        return ["game-checks", "engine-tests"]

    def setup_instructions(self, game: str) -> str:
        return (
            f"Set up {game} with a separate private Roblox test universe and place.\n"
            "In the GitHub test-place environment set ROBLOX_TEST_UNIVERSE_ID and "
            "ROBLOX_TEST_PLACE_ID as variables and ROBLOX_TEST_API_KEY as a secret. "
            "Restrict the key to that test universe and exclude publish access. "
            "See README.md for permissions and CI setup.\n"
            "Install Rokit, run rokit install, then python3 scripts/check.py."
        )


adapter = RobloxAdapter()
