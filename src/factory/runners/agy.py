"""Non-interactive Agy runner."""

from .base import TmuxRunner


class AgyRunner(TmuxRunner):
    agent = "agy"
    noninteractive = "-p"
