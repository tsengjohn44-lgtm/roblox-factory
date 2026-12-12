"""Non-interactive Codex runner."""

from .base import TmuxRunner


class CodexRunner(TmuxRunner):
    agent = "codex"
    noninteractive = "exec"
