"""Smoke tests for the installed distribution and its package layout."""

from importlib import import_module
from importlib.metadata import distribution
from pathlib import Path

import pytest


def test_distribution_metadata() -> None:
    metadata = distribution("roblox-factory").metadata
    assert metadata["Requires-Python"] == ">=3.12"


@pytest.mark.parametrize(
    "name",
    [
        "factory",
        "factory.adapters",
        "factory.adapters.roblox",
        "factory.baseline",
        "factory.brain",
        "factory.runners",
        "factory.sensors",
    ],
)
def test_package_imports(name: str) -> None:
    package = import_module(name)
    assert package.__file__ is not None
    assert Path(package.__file__).name == "__init__.py"
