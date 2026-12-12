import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from factory.config import load_config
from factory.models import QuotaReading
from factory.sensors import AgyUsageSensor, ClaudeStatuslineSensor, CodexSessionsSensor
from factory.store import Store

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests/fixtures/quota"
NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
SHORT_RESET = NOW + timedelta(hours=3)
WEEK_RESET = NOW + timedelta(days=4)


@pytest.fixture
def config():
    return load_config(ROOT / "config.example.yaml")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def cli(monkeypatch):
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    return run


def sample(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def write_cache(home, name="normal", age=0):
    path = home / ".factory/quota/claude.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sample(f"claude/{name}.json"))
    modified = (NOW - timedelta(minutes=age)).timestamp()
    os.utime(path, (modified, modified))
    return path


def write_session(home, name="normal"):
    path = home / f".codex/sessions/2026/01/05/{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sample(f"codex/{name}.jsonl"))
    return path


def test_normal_readings_and_store_round_trip(config, home, cli):
    write_cache(home)
    write_session(home)
    cli.return_value.stdout = sample("agy/normal.txt")
    readings = [
        ClaudeStatuslineSensor(config, clock=lambda: NOW).read(),
        CodexSessionsSensor(config).read(),
        AgyUsageSensor(config, clock=lambda: NOW).read(),
    ]
    assert readings == [
        QuotaReading("claude", 12.5, 0, SHORT_RESET, WEEK_RESET, NOW, "claude_statusline", 0.9),
        QuotaReading("codex", 32.5, 100, SHORT_RESET, WEEK_RESET, NOW, "codex_sessions", 0.6),
        QuotaReading("agy", 24.5, 19, SHORT_RESET, WEEK_RESET, NOW, "agy_usage", 0.3),
    ]
    with Store(":memory:") as store:
        for reading in readings:
            store.save_reading(reading)
            assert store.latest_reading(reading.agent) == reading
    assert cli.call_args.args == (["agy", "usage"],)
    assert cli.call_args.kwargs["check"]
    assert cli.call_args.kwargs["timeout"] > 0


def test_absent_sources(config, home, cli):
    cli.side_effect = FileNotFoundError()
    assert ClaudeStatuslineSensor(config).read() is None
    assert CodexSessionsSensor(config).read() is None
    assert AgyUsageSensor(config).read() is None


@pytest.mark.parametrize("name", ["missing", "malformed"])
def test_unusable_inputs(config, home, cli, name, caplog):
    write_cache(home, name)
    write_session(home, name)
    cli.return_value.stdout = sample(f"agy/{name}.txt")
    assert ClaudeStatuslineSensor(config).read() is None
    assert CodexSessionsSensor(config).read() is None
    assert AgyUsageSensor(config, clock=lambda: NOW).read() is None
    if name == "malformed":
        for source in ("claude_statusline", "codex_sessions", "agy_usage"):
            assert source in caplog.text
    assert "private-value" not in caplog.text


@pytest.mark.parametrize(("age", "trust"), [(10, 0.8), (11, 0.24)])
def test_claude_cache_age_adjusts_configured_trust(config, home, age, trust):
    config.sensor_trust.claude_statusline = 0.8
    config.stale_after_minutes = 10
    write_cache(home, age=age)
    sensor = ClaudeStatuslineSensor(config, clock=lambda: NOW)
    reading = sensor.read()
    assert reading.observed_at == NOW - timedelta(minutes=age)
    assert reading.trust == pytest.approx(trust)
    assert sensor.read() == reading


def test_claude_week_only_and_missing_reset(config, home):
    path = write_cache(home)
    path.write_text('{"rate_limits":{"seven_day":{"used_percentage":42}}}')
    reading = ClaudeStatuslineSensor(config).read()
    assert reading.used_pct_5h is None
    assert reading.used_pct_week == 42
    assert reading.resets_at_week is None


def test_claude_recovers_after_partial_cache_write(config, home, caplog):
    path = write_cache(home)
    sensor = ClaudeStatuslineSensor(config, clock=lambda: NOW)
    path.write_bytes(b'{"rate_limits":')
    assert sensor.read() is None
    assert "claude_statusline" in caplog.text
    write_cache(home)
    assert sensor.read().used_pct_5h == 12.5


@pytest.mark.parametrize("value", [True, -1, 101, "NaN", "Infinity", {}, []])
def test_reject_invalid_percentages(config, home, value):
    path = write_cache(home)
    path.write_text(json.dumps({"rate_limits": {"five_hour": {"used_percentage": value}}}))
    assert ClaudeStatuslineSensor(config).read() is None


@pytest.mark.parametrize("reset", [True, "2026-01-09T12:00:00", 10**50])
def test_reject_invalid_resets(config, home, reset):
    path = write_cache(home)
    window = {"used_percentage": 20, "resets_at": reset}
    path.write_text(json.dumps({"rate_limits": {"five_hour": window}}))
    assert ClaudeStatuslineSensor(config).read() is None


def test_codex_uses_event_time_across_files_and_recovers_after_bad_lines(config, home, caplog):
    config.sensor_trust.codex_sessions = 0.45
    active = write_session(home)
    with active.open("ab") as stream:
        stream.write(sample("codex/malformed.jsonl").encode())
        stream.write(b'\xff"rate_limits"\n')
        stream.write(sample("codex/stale.jsonl").encode())
    other = write_session(home, "stale")
    os.utime(other, (active.stat().st_mtime + 60,) * 2)
    reading = CodexSessionsSensor(config).read()
    assert reading.observed_at == NOW
    assert reading.used_pct_5h == 32.5
    assert reading.trust == 0.45
    assert "codex_sessions" in caplog.text
    assert "private-value" not in caplog.text


def test_codex_old_events_keep_their_age_and_cache_tracks_file_changes(config, home, monkeypatch):
    path = write_session(home, "stale")
    sensor = CodexSessionsSensor(config)
    scan = Mock(wraps=sensor._scan)
    monkeypatch.setattr(sensor, "_scan", scan)
    old = sensor.read()
    assert old == QuotaReading(
        "codex", 15, None, None, None, NOW - timedelta(hours=2), "codex_sessions", 0.6
    )
    assert sensor.read() == old
    scan.assert_called_once_with(path)
    with path.open("a") as stream:
        stream.write(sample("codex/normal.jsonl"))
    assert sensor.read().observed_at == NOW
    path.unlink()
    assert sensor.read() is None


def test_codex_unreadable_file_does_not_hide_another_session(config, home, monkeypatch, caplog):
    unreadable = write_session(home, "stale")
    write_session(home)
    original_open = Path.open

    def open_session(path, *args, **kwargs):
        if path == unreadable:
            raise PermissionError("private-value")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_session)
    assert CodexSessionsSensor(config).read().observed_at == NOW
    assert "codex_sessions" in caplog.text
    assert "private-value" not in caplog.text


def test_codex_labels_windows_by_duration(config, home):
    path = write_session(home)
    limits = {
        "primary": {"window_minutes": 10080, "used_percent": 54},
        "secondary": {"window_minutes": 60, "used_percent": 1},
    }
    event = {
        "timestamp": NOW.isoformat(),
        "type": "event_msg",
        "payload": {"type": "token_count", "rate_limits": limits},
    }
    path.write_text(json.dumps(event))
    reading = CodexSessionsSensor(config).read()
    assert reading.used_pct_5h is None
    assert reading.used_pct_week == 54


def test_agy_keeps_model_groups_separate(config, cli):
    config.agy_model_group = "Claude and GPT models"
    config.sensor_trust.agy_usage = 0.2
    cli.return_value.stdout = sample("agy/normal.txt")
    assert AgyUsageSensor(config, clock=lambda: NOW).read() == QuotaReading(
        "agy", 0, 100, None, WEEK_RESET, NOW, "agy_usage", 0.2
    )


def test_agy_drops_only_expired_windows(config, cli):
    cli.return_value.stdout = sample("agy/stale.txt")
    sensor = AgyUsageSensor(config, clock=lambda: NOW)
    assert sensor.read() is None
    cli.return_value.stdout += "Gemini Models  Weekly Limit Remaining  53%  2026-01-09T12:00:00Z"
    assert sensor.read() == QuotaReading("agy", None, 47, None, WEEK_RESET, NOW, "agy_usage", 0.3)


def test_agy_rejects_out_of_range_remaining_percentage(config, cli):
    cli.return_value.stdout = "Gemini Models  Weekly Limit Remaining  101%"
    assert AgyUsageSensor(config).read() is None


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired("private-value", 10),
        subprocess.CalledProcessError(1, "private-value"),
        RuntimeError("private-value"),
    ],
)
def test_agy_command_errors_are_private(config, cli, caplog, error):
    cli.side_effect = error
    assert AgyUsageSensor(config).read() is None
    assert "agy_usage" in caplog.text
    assert "private-value" not in caplog.text
