"""Scriptable local substitute for an agent, using the same supervisor and git checkout."""

import json
import subprocess
import sys
import time
from pathlib import Path

from ..config import Config
from ..models import Assignment
from .base import TmuxRunner


class FakeAgent(TmuxRunner):
    def __init__(
        self,
        config: Config,
        repo: Path,
        *,
        home: Path | None = None,
        agent: str = "codex",
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 0,
        delay: float = 0,
        commit: bool = True,
    ):
        super().__init__(config, repo, home=home)
        self.agent = agent
        self.script = {
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": exit_code,
            "delay": delay,
            "commit": commit,
        }

    def command(self, assignment: Assignment, prompt: str) -> list[str]:
        script = dict(self.script, issue=assignment.job.issue)
        return [sys.executable, "-I", "-m", "factory.runners.fake", json.dumps(script), prompt]


def _run(script: dict, prompt: str) -> int:
    print(script["stdout"], flush=True)
    print(script["stderr"], file=sys.stderr, flush=True)
    time.sleep(script["delay"])
    if script["commit"] and script["exit_code"] == 0:
        name = f"fake-job-{script['issue']}.txt"
        if Path(name).exists():
            name = f"fake-job-{script['issue']}-fix.txt"
        with Path(name).open("x", encoding="utf-8") as marker:
            marker.write(prompt)
        git = [
            "git",
            "-c",
            "user.name=FakeAgent",
            "-c",
            "user.email=fake@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
        ]
        subprocess.run([*git, "add", "--", name], check=True)
        subprocess.run([*git, "commit", "-m", "Complete fake job", "--", name], check=True)
    return script["exit_code"]


if __name__ == "__main__":
    sys.exit(_run(json.loads(sys.argv[1]), sys.argv[2]))
