"""Reference fix policy with at most one retry by the original author."""

from collections.abc import Sequence

from ..config import Config
from ..models import AgentState, FixDecision, FixEvent, JobType
from ..redaction import redact


class SimpleFixer:
    def __init__(self, config: Config):
        self.config = config

    def decide(self, event: FixEvent, agents: Sequence[AgentState]) -> FixDecision:
        """Keep retries local to the author and leave GitHub actions to the coordinator."""
        if any(path.partition("/")[0].casefold() == ".github" for path in event.changed_paths):
            return FixDecision("escalate", "Protected .github files changed.")
        if event.trigger == "limit":
            return FixDecision("requeue", "Quota limit reached during the fix.")
        if self.config.max_fix_attempts == 0:
            return FixDecision("escalate", "Automatic fixes are disabled.")
        if event.completed_fixes >= 1:
            return FixDecision("escalate", "The author's single retry failed.")
        if event.author not in self.config.routing[JobType.FIX].agents:
            return FixDecision("escalate", "The author is ineligible for the fix route.")
        if not any(agent.spec.name == event.author for agent in agents):
            return FixDecision("escalate", "The original author is unavailable.")
        return FixDecision(
            "retry",
            "Retry once with the author.",
            agent=event.author,
            context=tuple(redact(log) for log in event.logs),
        )
