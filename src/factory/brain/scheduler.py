# HUMAN-OWNED: Jonathan implements this. Codex: do not implement.
"""Custom scheduler contract. See CODEX_BUILD.md section 6.4."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from ..config import Config
from ..interfaces import Estimator
from ..models import AgentState, Assignment, Job


@dataclass
class HumanScheduler:
    config: Config

    def assign(
        self,
        jobs: Sequence[Job],
        agents: Sequence[AgentState],
        estimator: Estimator,
        now: datetime,
        capacity: int,
    ) -> list[Assignment]:
        """Return assignments for this poll under the configured routing and quota rules."""
        raise NotImplementedError
