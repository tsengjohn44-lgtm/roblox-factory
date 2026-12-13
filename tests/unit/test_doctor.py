import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from factory import doctor
from factory.cli import main

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests/fixtures"


@pytest.fixture
def user(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("git", "uv", "gh", "claude", "codex", "agy", "tmux"):
        (tools / name).symlink_to(FIXTURES / "setup/tool.sh")
    # An isolated PATH prevents falling through to installed clients.
    monkeypatch.setenv("PATH", str(tools))
    return tmp_path


@pytest.fixture
def configured(user):
    assert main(["init", "--no-statusline"]) == 0
    config = user / ".factory/config.yaml"
    config.write_text(config.read_text().replace("<model>", "fixture"))
    return user


def test_ready_reads_sensors_and_only_runs_status_commands(configured, capsys):
    cache = configured / ".factory/quota/claude.json"
    shutil.copyfile(FIXTURES / "quota/claude/normal.json", cache)
    sessions = configured / ".codex/sessions"
    sessions.mkdir(parents=True)
    shutil.copyfile(FIXTURES / "quota/codex/normal.jsonl", sessions / "sample.jsonl")
    assert main(["doctor"]) == 0
    out = capsys.readouterr()
    assert "FAIL" not in out.out and "private diagnostic" not in out.out + out.err
    for name in ("config.yaml", "factory.db", "tmux", "gh auth", "claude auth", "codex auth"):
        assert f"PASS {name}" in out.out
    for name in ("claude_statusline", "codex_sessions", "agy_usage"):
        assert f"{name} sensor" in out.out
    probes = (configured / "probes").read_text().splitlines()
    assert probes.count("agy usage") == 1
    assert "codex login status" in probes and "claude auth status" in probes
    os.utime(cache, (1, 1))
    assert main(["doctor"]) == 0
    assert "FAIL claude_statusline sensor (optional)" in capsys.readouterr().out


def test_doctor_is_read_only_and_reports_multiple_errors(user, capsys):
    (user / "bin/tmux").unlink()
    (user / "signed-out").touch()
    assert main(["doctor"]) == 1
    assert not (user / ".factory").exists()
    output = capsys.readouterr().out
    for name in ("factory.db", "config.yaml", "factory directories", "tmux", "gh auth"):
        assert f"FAIL {name}" in output
    assert "PASS git" in output


def test_bad_config_and_database_do_not_leak_or_trigger_agents(configured, capsys):
    (configured / ".factory/config.yaml").write_text("secret: [")
    (configured / ".factory/factory.db").write_text("broken")
    assert main(["doctor"]) == 1
    output = capsys.readouterr()
    assert "secret" not in output.out + output.err
    assert "FAIL factory.db" in output.out and "FAIL config.yaml" in output.out
    assert "claude" not in (configured / "probes").read_text()


def test_fresh_example_requires_models_and_provider_logins(user, capsys):
    assert main(["init", "--no-statusline"]) == 0
    (user / "signed-out").touch()
    (user / "bin/agy").unlink()
    assert main(["doctor"]) == 1
    output = capsys.readouterr()
    for name in ("claude models", "codex auth", "claude auth", "agy", "agy auth"):
        assert f"FAIL {name}" in output.out
    assert "private diagnostic" not in output.out + output.err


def test_doctor_catches_invalid_runner_commands_before_assignment(configured, capsys):
    config = configured / ".factory/config.yaml"
    config.write_text(config.read_text().replace("workspace-write", "danger-full-access"))
    assert main(["doctor"]) == 1
    assert "FAIL codex models" in capsys.readouterr().out


def test_only_configured_agents_are_probed_and_cold_caches_are_optional(configured, capsys):
    path = configured / ".factory/config.yaml"
    data = yaml.safe_load(path.read_bytes())
    del data["agents"]["agy"]
    for route in data["routing"].values():
        route["agents"] = [name for name in route["agents"] if name != "agy"]
    path.write_text(yaml.safe_dump(data))
    assert main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "agy" not in output and "agy" not in (configured / "probes").read_text()
    assert "FAIL codex_sessions sensor (optional)" in output
    assert "FAIL claude_statusline sensor (optional)" in output


def test_probes_time_out_without_echoing_cli_output(monkeypatch):
    def timeout(command, **kwargs):
        assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 10
        raise subprocess.TimeoutExpired(command, 10, stderr=b"secret")

    monkeypatch.setattr(subprocess, "run", timeout)
    assert not doctor._probe("gh", "auth", "status")


def test_setup_wrappers_work_outside_checkout(tmp_path, monkeypatch):
    repo = tmp_path / "example checkout"
    shutil.copytree(ROOT / "scripts", repo / "scripts", symlinks=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{repo}/bin:/usr/bin:/bin")
    check = repo / "scripts/doctor.sh"
    bootstrap = repo / "scripts/bootstrap.sh"
    missing = subprocess.run([check], capture_output=True, text=True)
    assert missing.returncode == 1 and "bootstrap.sh" in missing.stderr
    for path in (repo / "bin/uv", repo / ".venv/bin/factory"):
        path.parent.mkdir(parents=True)
        path.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/calls"\n')
        path.chmod(0o700)
    subprocess.run([bootstrap, "--no-statusline"], check=True)
    subprocess.run([check], check=True)
    assert (tmp_path / "calls").read_text().splitlines() == [
        "sync --locked",
        "init --no-statusline",
        "doctor",
    ]
