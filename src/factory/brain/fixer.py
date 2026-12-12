# HUMAN-OWNED: Jonathan implements this. Codex: do not implement.
"""Custom fix policy contract. See CODEX_BUILD.md section 6.5."""

from collections.abc import Sequence
from dataclasses import dataclass

from ..config import Config
from ..models import AgentState, FixDecision, FixEvent


@dataclass
class HumanFixer:
    config: Config

    def decide(self, event: FixEvent, agents: Sequence[AgentState]) -> FixDecision:
        """Request a retry, requeue or escalation without writing to GitHub."""
        raise NotImplementedError
