"""Read Claude Code's cached status line without starting an agent."""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from ..models import QuotaReading
from ._common import Sensor, Window, timestamp, utc_now


@dataclass
class ClaudeStatuslineSensor(Sensor):
    source = "claude_statusline"
    path: Path = field(default_factory=lambda: Path.home() / ".factory/quota/claude.json")
    clock: Callable[[], datetime] = utc_now

    def _read(self) -> QuotaReading:
        # Use the mtime of the file we actually read, even if the hook replaces it.
        with self.path.open("rb") as stream:
            observed = timestamp(os.fstat(stream.fileno()).st_mtime)
            limits = json.load(stream)["rate_limits"]
        trust = self.config.sensor_trust.claude_statusline
        if self.clock() - observed > timedelta(minutes=self.config.stale_after_minutes):
            trust *= 0.3
        return self._reading(
            "claude",
            observed,
            Window.from_json(limits.get("five_hour"), "used_percentage"),
            Window.from_json(limits.get("seven_day"), "used_percentage"),
            trust,
        )
