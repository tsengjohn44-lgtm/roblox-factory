"""Find the newest subscription quota event across local Codex sessions."""

import json
import logging
import stat
from dataclasses import dataclass, field
from pathlib import Path

from ..models import QuotaReading
from ._common import Sensor, Window, timestamp

logger = logging.getLogger(__name__)


@dataclass
class CodexSessionsSensor(Sensor):
    source = "codex_sessions"
    sessions_dir: Path = field(default_factory=lambda: Path.home() / ".codex/sessions")
    # Retain only quota readings, never the session contents. Drop removed logs on each poll.
    _cache: dict[tuple[Path, int, int, int], QuotaReading | None] = field(
        default_factory=dict, init=False, repr=False
    )

    def _read(self) -> QuotaReading | None:
        current = {}
        latest = None
        for path in self.sessions_dir.rglob("*.jsonl"):
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                key = (path, info.st_ino, info.st_size, info.st_mtime_ns)
                reading = self._cache[key] if key in self._cache else self._scan(path)
            except OSError:
                logger.warning("%s: unreadable session file", self.source)
                continue
            current[key] = reading
            if reading and (latest is None or reading.observed_at >= latest.observed_at):
                latest = reading
        self._cache = current
        return latest

    def _scan(self, path: Path) -> QuotaReading | None:
        latest = None
        malformed = False
        with path.open("rb") as stream:
            for line in stream:
                if b'"rate_limits"' not in line:
                    continue
                try:
                    reading = self._event(json.loads(line))
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    OverflowError,
                    OSError,
                    RecursionError,
                ):
                    # An active session can end with a partially written event.
                    malformed = True
                    continue
                if reading and (latest is None or reading.observed_at >= latest.observed_at):
                    latest = reading
        if malformed:
            logger.warning("%s: skipped malformed quota event", self.source)
        return latest

    def _event(self, event: dict) -> QuotaReading | None:
        if event.get("type") != "event_msg":
            return None
        payload = event.get("payload", {})
        if payload.get("type") != "token_count":
            return None
        limits = payload.get("rate_limits")
        if limits is None or limits.get("limit_id") not in (None, "codex"):
            return None

        windows = {}
        for key, default_minutes in (("primary", 300), ("secondary", 10080)):
            window = limits.get(key)
            if window is not None:
                minutes = window.get("window_minutes", default_minutes)
                windows[minutes] = Window.from_json(window, "used_percent")
        return self._reading(
            "codex",
            timestamp(event.get("timestamp")),
            windows.get(300, Window()),
            windows.get(10080, Window()),
            self.config.sensor_trust.codex_sessions,
        )
