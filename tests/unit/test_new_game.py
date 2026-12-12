"""Exercise template creation using only temporary storage and simulated GitHub writes."""

import json
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from factory import cli
from factory.adapters.base import load_adapter, repository_adapter
from factory.github import GitHubClient, GitHubError
from factory.new_game import new_game


def test_dry_run_tree_without_config_git_or_network(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unexpected command")))
    args = ["new-game", "test-obby", "--platform", "roblox", "--dry-run"]
    assert cli.main(args) == 0
    target = tmp_path / "test-obby"
    assert not (target / ".git").exists() and not (tmp_path / ".factory").exists()
    assert not list(target.rglob("__pycache__"))
    assert (target / ".gitignore").is_file() and (target / ".luaurc").is_file()
    project = json.loads((target / "default.project.json").read_bytes())
    assert project["name"] == "test-obby"
    assert project["tree"]["ReplicatedStorage"]["Shared"]["$path"] == "src/shared"
    assert "test-obby" in (target / "src/shared/Project.luau").read_text()
    for folder in ["src/server", "src/client", "tests/unit", "tests/engine"]:
        assert list((target / folder).glob("*.luau"))
    tools = tomllib.loads((target / "rokit.toml").read_text())["tools"]
    assert set(tools) == {"lune", "selene", "rojo", "luau-lsp", "stylua"}
    assert all("@" in pin and "latest" not in pin for pin in tools.values())
    adapter = repository_adapter(target)
    assert adapter.name == "roblox"
    workflow = yaml.safe_load((target / ".github/workflows/ci.yml").read_text())
    assert set(workflow["jobs"]) == set(adapter.required_ci_checks())
    assert (target / ".github/actions/checks/action.yml").is_file()
    assert "/.github/ @game-owner" in (target / ".github/CODEOWNERS").read_text()
    engine = workflow["jobs"]["engine-tests"]
    assert engine["environment"] == "test-place"
    assert "base.sha" in engine["steps"][0]["with"]["ref"]
    assert "ROBLOX_TEST_API_KEY" not in str(workflow["jobs"]["game-checks"])
    assert "ROBLOX_TEST_API_KEY" in capsys.readouterr().out
    (target / "README.md").write_text("preserved")
    assert cli.main(args) == 1
    assert (target / "README.md").read_text() == "preserved"


@pytest.mark.parametrize(
    "name", ["../bad", "/tmp/escape", "foo/bar", "-x", ".", "a b", "bad\n", ""]
)
def test_reject_unsafe_name(tmp_path, name):
    with pytest.raises(ValueError):
        new_game(name, load_adapter("roblox"), tmp_path, dry_run=True)
    assert not list(tmp_path.iterdir())


def test_reject_unknown_platform_symlinks_and_unsafe_target(tmp_path):
    assert repository_adapter(tmp_path) is None
    for name in ("other", "../roblox", "roblox.adapter"):
        with pytest.raises(ValueError):
            load_adapter(name)
    (tmp_path / ".factory-platform").symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError):
        repository_adapter(tmp_path)
    (tmp_path / "game").symlink_to(tmp_path / "missing")
    with pytest.raises(FileExistsError):
        new_game("game", load_adapter("roblox"), tmp_path, dry_run=True)


def test_live_setup_private_main_protection_and_labels(tmp_path, factory_config, monkeypatch, git):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".gitconfig").write_text("[user]\n name = Test\n email = test@example.invalid\n")
    gh = Mock(side_effect=["owner", "private repo created"])
    monkeypatch.setattr("factory.new_game._gh", gh)
    requests = Mock(
        return_value={
            "required_status_checks": {"strict": True, "contexts": ["game-checks", "engine-tests"]},
            "required_pull_request_reviews": {"require_code_owner_reviews": True},
            "enforce_admins": {"enabled": True},
        }
    )
    monkeypatch.setattr(GitHubClient, "_request", requests)
    labels = Mock()
    monkeypatch.setattr(GitHubClient, "bootstrap_labels", labels)
    target = new_game(
        "game", load_adapter("roblox"), tmp_path, dry_run=False, config=factory_config
    )
    assert gh.call_args.args == (
        "repo",
        "create",
        "owner/game",
        "--private",
        "--source=.",
        "--remote=origin",
        "--push",
    )
    assert gh.call_args.kwargs["cwd"] == target
    assert git(target, "branch", "--show-current") == "main"
    assert "/.github/ @owner" in git(target, "show", "HEAD:.github/CODEOWNERS")
    assert git(target, "show", "HEAD:.factory-platform") == "roblox"
    assert requests.call_args.args[:2] == ("PUT", "branches/main/protection")
    rules = requests.call_args.kwargs["data"]
    assert rules["required_status_checks"] == {
        "strict": True,
        "contexts": ["game-checks", "engine-tests"],
    }
    assert rules["required_pull_request_reviews"]["require_code_owner_reviews"] is True
    assert rules["enforce_admins"] and not rules["allow_force_pushes"]
    labels.assert_called_once_with(factory_config)


def test_setup_fails_closed_if_protection_unavailable(tmp_path, factory_config, monkeypatch):
    monkeypatch.setattr("factory.new_game._gh", Mock(return_value="owner"))
    monkeypatch.setattr("factory.new_game._git", Mock())
    monkeypatch.setattr(GitHubClient, "_request", Mock(return_value={}))
    bootstrap = Mock()
    monkeypatch.setattr(GitHubClient, "bootstrap_labels", bootstrap)
    with pytest.raises(GitHubError):
        new_game("game", load_adapter("roblox"), tmp_path, dry_run=False, config=factory_config)
    bootstrap.assert_not_called()
    assert (tmp_path / "game/README.md").exists()


def test_creation_failure_hides_cli_diagnostics(tmp_path, factory_config, monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_config", lambda path: factory_config)
    monkeypatch.setattr(
        subprocess,
        "run",
        Mock(side_effect=subprocess.CalledProcessError(1, ["gh"], stderr="sensitive details")),
    )
    assert (
        cli.main(["new-game", "sample", "--platform", "roblox", "--output-dir", str(tmp_path)]) == 1
    )
    assert "sensitive details" not in capsys.readouterr().err
    assert not (tmp_path / "sample").exists()


def test_helper_is_the_same_file_as_packaged_version():
    helper = Path(__file__).parents[2] / "scripts/roblox-cloud-test.py"
    packaged = load_adapter("roblox").template_dir() / "scripts/roblox-cloud-test.py"
    assert helper.read_bytes() == packaged.read_bytes()
