"""The installed adapter runs fixed, local checks before the coordinator may push."""

import hashlib
import io
import subprocess
from dataclasses import replace
from unittest.mock import Mock

import pytest

from factory.adapters.base import load_adapter
from factory.adapters.roblox.template.scripts import check
from factory.daemon import Daemon, Running
from factory.models import Attempt, BrainVersions, CheckResult, JobState
from factory.queue import mirror


def test_local_checks_use_fixed_argv_and_strip_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("ROBLOX_TEST_API_KEY", "never-forward")
    monkeypatch.setattr(check, "definitions", lambda: tmp_path / "defs")
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", run)
    results = load_adapter("roblox").local_checks(tmp_path)
    assert all(r.passed for r in results)
    assert [c.args[0][0] for c in run.call_args_list] == [
        "stylua",
        "selene",
        "rojo",
        "luau-lsp",
        "lune",
        "rojo",
    ]
    for call in run.call_args_list:
        assert call.kwargs["cwd"] == tmp_path
        assert "ROBLOX_TEST_API_KEY" not in call.kwargs["env"]
        assert call.kwargs["timeout"] > 0


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired("tool", 120),
        subprocess.CompletedProcess([], 1),
    ],
)
def test_fail_fast_when_local_tool_fails(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(check, "definitions", lambda: tmp_path / "defs")
    run = Mock(side_effect=[failure])
    monkeypatch.setattr(subprocess, "run", run)
    (result,) = load_adapter("roblox").local_checks(tmp_path)
    assert not result.passed and result.name == "StyLua" and run.call_count == 1


def test_cached_types_checked_against_pin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(check, "DIGEST", hashlib.sha256(b"good").hexdigest())
    fetch = Mock(side_effect=[io.BytesIO(b"good"), io.BytesIO(b"bad")])
    monkeypatch.setattr(check.urllib.request, "urlopen", fetch)
    path = check.definitions()
    assert check.definitions() == path and fetch.call_count == 1
    path.write_bytes(b"tampered")
    (result,) = load_adapter("roblox").local_checks(tmp_path)
    assert not result.passed and result.name == "Luau definitions"


@pytest.mark.parametrize("checks", [[], [CheckResult("Lune", False, "private")]])
def test_daemon_requires_adapter_checks_and_blocks_failed_local_push(
    database, remote, game, factory_config, checks, now, monkeypatch
):
    adapter = Mock()
    adapter.required_ci_checks.return_value = ["engine", "build"]
    adapter.local_checks.return_value = checks
    daemon = Daemon(
        factory_config, database, remote, game, {}, [], adapter=adapter, required_checks=["custom"]
    )
    assert daemon.required == {"build", "engine", "custom"}
    job = mirror(remote.repo, remote.get_issue(7), None)
    attempt = Attempt(
        "test", remote.repo, 7, "codex", "standard", job.job_type, now, BrainVersions()
    )
    running = Running(attempt, game, "a" * 40, None)
    monkeypatch.setattr("factory.daemon.completed_head", lambda *args: "b" * 40)
    result = daemon._finish(job, running, replace(attempt, outcome="success", ended_at=now))
    assert result.state == JobState.ESCALATED and not result.pending_sha
    assert "private" not in result.escalation_reason
    adapter.local_checks.assert_called_once_with(game)
