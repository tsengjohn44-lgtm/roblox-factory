import json
import subprocess
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from factory.models import JobType
from factory.redaction import redact
from factory.runners import _worker, base
from factory.runners.agy import AgyRunner
from factory.runners.claude import ClaudeRunner
from factory.runners.codex import CodexRunner
from factory.runners.fake import FakeAgent
from factory.runners.prompts import PROMPTS, render_prompt
from factory.worktrees import prepare_worktree


@pytest.mark.parametrize("runner_type", [ClaudeRunner, CodexRunner, AgyRunner])
def test_vendor_argv_uses_selected_tier_and_literal_prompt(runner_type, runner_config, task, game):
    runner = runner_type(runner_config, game)
    assignment, _ = task(agent=runner.agent)
    prompt = "quoted 'text'; $(touch unexpected)\n{model}"
    with pytest.raises(ValueError, match="model name"):
        runner.command(assignment, prompt)
    provider = runner_config.agents[runner.agent]
    provider.tiers["standard"] = "configured-model"
    args = runner.command(assignment, prompt)
    assert args[0] == runner.agent
    assert runner.noninteractive in args
    assert args[args.index("--model") + 1] == "configured-model"
    assert args[-1] == prompt
    provider.cmd = [runner.agent, "{prompt}"]
    with pytest.raises(ValueError, match="non-interactive"):
        runner.command(assignment, prompt)


@pytest.mark.parametrize("kind", list(JobType))
def test_each_stage_renders_once_and_redacts_context(kind, game, task):
    job = task(kind=kind, body="Use {repo_rules} literally\npassword=secret-text")[0].job
    prompt = render_prompt(job, game)
    assert "Use {repo_rules} literally" in prompt
    assert "Keep fixture rules intact." in prompt
    assert "secret-text" not in prompt
    assert prompt.strip().endswith("Update docs/status.md before you stop.")
    assert ("## Failure log" in prompt) == (kind == JobType.FIX)


def test_retry_renders_failure_context_for_original_job(task, game):
    job = task()[0].job
    prompt = render_prompt(job, game, failure_log="test failed", review_comments="retry it")
    assert "test failed" in prompt and "retry it" in prompt


@pytest.mark.parametrize(
    "flag",
    [
        "--cd=..",
        "--add-dir",
        "-C/tmp",
        "--worktree",
        "--yolo",
        "--sandbox=danger-full-access",
        "--permission-mode=bypassPermissions",
    ],
)
def test_reject_checkout_overrides(game, runner_config, task, flag):
    config = runner_config.agents["codex"]
    config.tiers["standard"] = "configured"
    config.cmd.insert(2, flag)
    with pytest.raises(ValueError, match="overrides"):
        CodexRunner(runner_config, game).command(task()[0], "prompt")


def test_trend_template_and_rules_boundary(task, tmp_path):
    assert (
        (PROMPTS / "trend-scout.md")
        .read_text()
        .strip()
        .endswith("Update docs/status.md before you stop.")
    )
    (tmp_path / "AGENTS.md").symlink_to(tmp_path.parent / "other")
    with pytest.raises(ValueError):
        render_prompt(task()[0].job, tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer private-value",
        "GITHUB_TOKEN=private-value",
        '{"api_key": "private-value"}',
        "https://user:private-value@example.invalid",
        "ghp_private-value",
        "sk-ant-private-value",
        "-----BEGIN PRIVATE KEY-----\nprivate-value\n-----END PRIVATE KEY-----",
    ],
)
def test_redaction(text):
    assert "private-value" not in redact(text)
    assert "[REDACTED]" in redact(text)


def test_stream_capture_hides_multiline_key_and_detects_limit_without_newline():
    stream = StringIO(
        "first\n-----BEGIN RSA PRIVATE KEY-----\nsecret\n-----END RSA PRIVATE KEY-----\nwindow full"
    )
    log = StringIO()
    assert _worker._capture(stream, log, ["window full"])
    assert log.getvalue() == "first\n[REDACTED]\nwindow full"


def test_tmux_is_private_and_failure_is_reaped(game, tmp_path, runner_config, task, monkeypatch):
    assignment, attempt = task()
    path = prepare_worktree(game, assignment.job)
    runner = FakeAgent(runner_config, game)
    monkeypatch.setenv("OPENAI_API_KEY", "private-value")
    monkeypatch.setenv("GIT_DIR", "ignored")
    real_run = subprocess.run
    tmux = Mock(
        side_effect=[subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)]
    )

    def dispatch(argv, **kwargs):
        if argv[0] == "tmux":
            return tmux(argv, **kwargs)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", dispatch)
    runner.start(assignment, attempt, path, "--unexpected token=private-value")
    command = tmux.call_args.args[0]
    assert command[command.index("-c") + 1] == str(path)
    assert command[command.index("-n") + 1] == "codex-7"
    assert "private-value" not in repr(tmux.call_args)
    assert "GIT_DIR" not in tmux.call_args.kwargs["env"]
    directory = Path(command[-1])
    request = json.loads((directory / "request").read_text())
    assert request["timeout"] == 45 * 60
    assert "private-value" not in request["argv"][-1]
    assert not request["argv"][-1].startswith("-")
    assert runner.poll(attempt.id).outcome == "failure"
    assert not directory.exists()
    runner.stop(attempt.id)


@pytest.mark.parametrize(
    "change",
    [
        {"id": "../bad"},
        {"issue": 8},
        {"agent": "agy"},
        {"model_tier": "cheap"},
        {"job_type": JobType.REVIEW},
        {"outcome": "success"},
    ],
)
def test_invalid_attempt_cannot_launch(game, runner_config, task, change, monkeypatch):
    assignment, attempt = task()
    monkeypatch.setattr(base._Run, "tmux", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="invalid attempt"):
        FakeAgent(runner_config, game).start(assignment, replace(attempt, **change), game, "")


def test_refuse_main_checkout_and_existing_logs(game, runner_config, task, tmp_path, monkeypatch):
    assignment, attempt = task()
    runner = FakeAgent(runner_config, game)
    monkeypatch.setattr(base._Run, "tmux", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="linked worktree"):
        runner.start(assignment, attempt, game, "test")
    log = tmp_path / ".factory/logs/attempts/try-7.log"
    log.parent.mkdir(parents=True)
    log.write_text("old")
    with pytest.raises(FileExistsError):
        runner.launch(assignment, attempt)
    assert log.read_text() == "old"
    assert not list((tmp_path / ".factory").glob("factory-*"))


def test_missing_executable_has_safe_failure_result(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    log = tmp_path / "log"
    request = dict(
        worktree=str(tmp_path), argv=["missing-private-value"], log=str(log), patterns=[], timeout=2
    )
    (tmp_path / "request").write_text(json.dumps(request))
    _worker.main(tmp_path)
    assert (tmp_path / "result").read_text() == "failure"
    assert "private-value" not in log.read_text()
    assert not (tmp_path / "request").exists()
