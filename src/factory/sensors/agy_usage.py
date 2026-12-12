"""Read one Antigravity model group's remaining quota as usage percentages."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ..models import QuotaReading
from ._common import Sensor, Window, timestamp, utc_now

_ROW = re.compile(
    r"(.+?) (Five Hour|Weekly) Limit Remaining (\d+(?:\.\d+)?)%(?: (\S+))?", re.IGNORECASE
)


@dataclass
class AgyUsageSensor(Sensor):
    source = "agy_usage"
    clock: Callable[[], datetime] = utc_now

    def _read(self) -> QuotaReading:
        result = subprocess.run(
            ["agy", "usage"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            timeout=10,
            check=True,
        )
        observed = self.clock()
        windows = {}
        for line in result.stdout.splitlines():
            match = _ROW.fullmatch(" ".join(line.split()))
            if not match:
                continue
            group, period, remaining, reset_text = match.groups()
            if group.casefold() != self.config.agy_model_group.casefold():
                continue
            reset = timestamp(reset_text) if reset_text else None
            # The CLI can repeat cached values past a reset. Don't re-date those counters.
            if reset is not None and reset <= observed:
                continue
            windows[period.casefold()] = Window(100 - float(remaining), reset)
        return self._reading(
            "agy",
            observed,
            windows.get("five hour", Window()),
            windows.get("weekly", Window()),
            self.config.sensor_trust.agy_usage,
        )
