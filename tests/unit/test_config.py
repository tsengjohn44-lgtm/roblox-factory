from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from factory.config import Config, load_config
from factory.models import BrainVersions, JobType

EXAMPLE = Path(__file__).parents[2] / "config.example.yaml"


@pytest.fixture
def settings():
    return yaml.safe_load(EXAMPLE.read_text())


def test_example():
    config = load_config(EXAMPLE)
    assert config.brain == BrainVersions()
    assert config.monthly_cost == 60
    assert config.routing[JobType.REVIEW].agents == ["codex", "claude"]
    assert config.routing[JobType.FIX].tier == "cheap"
    assert config.agent_spec("codex").cmd == (
        "codex",
        "exec",
        "--sandbox",
        "workspace-write",
        "--model",
        "{model}",
        "{prompt}",
    )
    assert config.sensor_trust.claude_statusline == 0.9


def test_default_path_and_overrides(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / ".factory" / "config.yaml"
    path.parent.mkdir()
    settings["brain"] = {"scheduler": "human"}
    del settings["poll_seconds"]
    del settings["agy_model_group"]
    settings["routing"]["plan"]["agents"] = ["agy"]
    path.write_text(yaml.safe_dump(settings))
    config = load_config()
    assert config.brain == BrainVersions(scheduler="human")
    assert config.routing[JobType.PLAN].agents == ["agy"]
    assert config.poll_seconds == 60
    assert config.agy_model_group == "Gemini Models"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("poll_seconds", 0),
        ("timeout_minutes", True),
        ("max_parallel_jobs", -1),
        ("sensor_trust.aga", 1),
        ("sensor_trust.agy_usage", 1.1),
        ("agy_model_group", "  "),
        ("alpha", -1),
        ("brain.fixer", "missing"),
        ("brain.schedulr", "human"),
        ("max_fix_attempts", 3),
        ("agents.agy.monthly_cost", float("nan")),
        ("agents.agy.monthly_cost", -1),
        ("routing.fix.tier", "fast"),
        ("routing.fix.agents", ["someone"]),
        ("routing.test.agents", []),
        ("routing.test.agents", ["codex", "codex"]),
        ("agents.codex.cmd", ["codex", "exec"]),
        ("agents.codex.tiers", {"cheap": "m"}),
        ("agents.codex.limit_patterns", ["["]),
        ("agents.agy.limit_patterns", [" .* "]),
        ("agents.codex.secret", "never-print-this"),
    ],
)
def test_invalid_settings(settings, key, value):
    target = settings
    *parts, name = key.split(".")
    for part in parts:
        target = target[part]
    target[name] = value
    with pytest.raises(ValidationError) as exc:
        Config.model_validate(settings)
    assert "never-print-this" not in str(exc.value)


def test_missing_route(settings):
    del settings["routing"]["plan"]
    with pytest.raises(ValidationError, match="each job type"):
        Config.model_validate(settings)


@pytest.mark.parametrize("data", ["a: 1\na: 2", "a: [", "!!python/object:object {}", ""])
def test_bad_yaml(tmp_path, data):
    path = tmp_path / "bad.yaml"
    path.write_text(data)
    with pytest.raises(ValueError):
        load_config(path)
