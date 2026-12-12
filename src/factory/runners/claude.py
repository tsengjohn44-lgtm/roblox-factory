"""Non-interactive Claude runner."""

from .base import TmuxRunner


class ClaudeRunner(TmuxRunner):
    agent = "claude"
    noninteractive = "-p"
