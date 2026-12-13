"""Exercise setup with temporary user settings, quota input and coordinator state."""

import io
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from factory.cli import main
from factory.config import load_config
from factory.sensors import ClaudeStatuslineSensor
from factory.store import SCHEMA_VERSION, Store

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts/claude-statusline.sh"
NORMAL = ROOT / "tests/fixtures/quota/claude/normal.json"


@pytest.fixture
def user(tmp_path, monkeypatch):
    root = tmp_path / "user's folder $test"
    root.mkdir()
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.chdir(root)
    return root


def test_init_without_terminal_is_private_and_repeatable(user, monkeypatch, job):
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    home = user / ".factory"
    assert main(["init"]) == 0
    assert not (user / ".claude").exists()
    for directory in (home, home / "quota", home / "logs/attempts"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    config = home / "config.yaml"
    assert config.read_bytes() == (ROOT / "config.example.yaml").read_bytes()
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert load_config().brain.scheduler == "baseline"
    assert (home / "factory.db").is_file()
    with Store() as store:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        store.save_job(job())
    config.write_text("# keep my edits")
    (home / "PAUSE").touch()
    assert main(["init", "--no-statusline"]) == 0
    assert config.read_text() == "# keep my edits"
    assert (home / "PAUSE").exists()
    with Store() as store:
        assert store.jobs() == [job()]


@pytest.mark.parametrize("reply", ["", "\n", "no\n", "yes\n"])
def test_prompt_needs_consent(user, monkeypatch, reply, capsys):
    terminal = io.StringIO(reply)
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", terminal)
    assert main(["init"]) == 0
    assert "[y/N]" in capsys.readouterr().out
    assert (user / ".claude/settings.json").exists() == (reply == "yes\n")
    assert (user / ".factory/claude-statusline.sh").exists() == (reply == "yes\n")


def test_opt_in_preserves_settings_and_installed_command_works(user, monkeypatch):
    directory = user / "Claude config"
    directory.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(directory))
    settings = directory / "settings.json"
    original = {"permissions": {"deny": ["example"]}, "theme": "dark"}
    settings.write_text(json.dumps(original))
    for _ in range(2):
        assert main(["init", "--install-statusline"]) == 0
    assert not (user / ".claude").exists()
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    data = json.loads(settings.read_bytes())
    line = data.pop("statusLine")
    assert data == original
    hook = user / ".factory/claude-statusline.sh"
    assert stat.S_IMODE(hook.stat().st_mode) == 0o700
    assert line == {"type": "command", "command": shlex.quote(str(hook))}
    assert hook.read_bytes() == SCRIPT.read_bytes()
    result = subprocess.run(
        ["/bin/bash", "-c", line["command"]],
        input=NORMAL.read_bytes(),
        capture_output=True,
        check=True,
    )
    assert result.stdout == b"Used 5h 12.5% | 7d 0%\n"
    cache = user / ".factory/quota/claude.json"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    limits = json.loads(NORMAL.read_bytes())["rate_limits"]
    assert json.loads(cache.read_bytes()) == {"rate_limits": limits}
    reading = ClaudeStatuslineSensor(load_config()).read()
    assert reading.used_pct_5h == 12.5 and reading.used_pct_week == 0
    assert reading.resets_at_5h.timestamp() == limits["five_hour"]["resets_at"]


@pytest.mark.parametrize(
    "text",
    ['{"statusLine":{"command":"secret"}}', "secret", "[]", '{"key":"secret","key":1}'],
)
def test_conflict_never_overwrites_or_displays_settings(user, text, capsys):
    settings = user / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(text)
    assert main(["init", "--install-statusline"]) == 1
    assert settings.read_text() == text
    assert not (user / ".factory/claude-statusline.sh").exists()
    output = capsys.readouterr()
    assert output.err and "secret" not in output.err + output.out


@pytest.mark.parametrize("link", [".claude/settings.json", ".factory/claude-statusline.sh"])
def test_installer_leaves_link_targets_untouched(user, link):
    target = user / "unrelated"
    target.write_text("{}")
    path = user / link
    path.parent.mkdir()
    path.symlink_to(target)
    assert main(["init", "--install-statusline"]) == 1
    assert path.is_symlink() and target.read_text() == "{}"


def test_standalone_hook_projects_only_quota_and_keeps_last_good_reading(user):
    cache = user / ".factory/quota/claude.json"
    data = {"seven_day": {"used_percentage": 100, "extra": "secret"}, "private": "secret"}
    payload = json.dumps({"rate_limits": data, "cwd": "secret"})
    result = subprocess.run([SCRIPT], input=payload, capture_output=True, text=True, check=True)
    assert result.stdout == "Used 7d 100%\n"
    assert json.loads(cache.read_bytes()) == {
        "rate_limits": {"seven_day": {"used_percentage": 100}}
    }
    os.utime(cache, (1, 1))
    before = cache.read_bytes()
    for bad in (
        "secret",
        "{}",
        "null",
        '{"rate_limits": {"five_hour": {}}}',
        '{"rate_limits":{"five_hour":{"used_percentage":101}}}',
        '{"rate_limits":{"five_hour":{"used_percentage":true}}}',
        '{"rate_limits":{"five_hour":{"used_percentage":0,"resets_at":"secret"}}}',
    ):
        result = subprocess.run([SCRIPT], input=bad, capture_output=True, text=True, check=True)
        assert not result.stdout and not result.stderr
        assert cache.read_bytes() == before and cache.stat().st_mtime == 1
    assert list(cache.parent.iterdir()) == [cache]
