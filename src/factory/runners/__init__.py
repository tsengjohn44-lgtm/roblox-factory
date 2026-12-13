"""Agent process runners."""

from .agy import AgyRunner
from .claude import ClaudeRunner
from .codex import CodexRunner

RUNNERS = {runner.agent: runner for runner in (ClaudeRunner, CodexRunner, AgyRunner)}
