from datetime import UTC, datetime
from inspect import getdoc, getmembers, isfunction

import pytest

from factory.interfaces import (
    AgentRunner,
    Estimator,
    Fixer,
    PlatformAdapter,
    QuotaSensor,
    Scheduler,
)
from factory.models import QuotaReading


@pytest.mark.parametrize(
    ("short", "week", "trust"),
    [
        (101, None, 0.5),
        (0, -1, 1),
        (None, None, 1.1),
        (float("nan"), 20, 0),
    ],
)
def test_quota_ranges(short, week, trust):
    with pytest.raises(ValueError):
        QuotaReading("agent", short, week, None, None, datetime.now(UTC), "test", trust)


@pytest.mark.parametrize(
    "contract", [Scheduler, Estimator, Fixer, QuotaSensor, AgentRunner, PlatformAdapter]
)
def test_contracts_document_their_methods(contract):
    methods = [m for name, m in getmembers(contract, isfunction) if not name.startswith("_")]
    assert methods and all(getdoc(m) and "return" in m.__annotations__ for m in methods)
