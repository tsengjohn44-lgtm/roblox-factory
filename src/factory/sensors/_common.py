"""Input validation and the failure boundary shared by quota sensors."""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar

from ..config import Config
from ..models import QuotaReading

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: object) -> datetime:
    """Normalize Unix seconds and timezone-aware ISO timestamps to UTC."""
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    raise ValueError("invalid quota timestamp")


@dataclass(frozen=True)
class Window:
    used: float | None = None
    reset: datetime | None = None

    @classmethod
    def from_json(cls, data: dict | None, key: str) -> "Window":
        if data is None:
            return cls()
        value = data.get(key)
        if value is None:
            return cls()
        if isinstance(value, bool):
            raise ValueError("invalid quota percentage")
        reset = data.get("resets_at")
        return cls(float(value), timestamp(reset) if reset is not None else None)


@dataclass
class Sensor(ABC):
    config: Config
    source: ClassVar[str]

    def read(self) -> QuotaReading | None:
        """Isolate each external source. Never log input, paths or exception messages."""
        try:
            return self._read()
        except Exception as exc:
            logger.warning("%s: quota unavailable (%s)", self.source, type(exc).__name__)
            return None

    @abstractmethod
    def _read(self) -> QuotaReading | None: ...

    def _reading(
        self, agent: str, observed: datetime, short: Window, week: Window, trust: float
    ) -> QuotaReading:
        if short.used is None and week.used is None:
            raise ValueError("missing quota usage")
        return QuotaReading(
            agent, short.used, week.used, short.reset, week.reset, observed, self.source, trust
        )
