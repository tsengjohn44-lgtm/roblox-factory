"""Resolve only adapters shipped inside this package."""

import re
from importlib import import_module
from pathlib import Path

from ..interfaces import PlatformAdapter


def load_adapter(name: str) -> PlatformAdapter:
    if (
        not re.fullmatch("[a-z][a-z0-9_]*", name)
        or not (Path(__file__).parent / name / "adapter.py").is_file()
    ):
        raise ValueError("unknown platform")
    return import_module(f".{name}.adapter", __package__).adapter


def repository_adapter(repo: Path) -> PlatformAdapter | None:
    marker = repo / ".factory-platform"
    if marker.is_symlink():
        raise ValueError("invalid platform marker")
    if not marker.exists():
        return None
    return load_adapter(marker.read_text(encoding="utf-8").strip())
