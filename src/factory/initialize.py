"""Initialize local coordinator state and optionally install a Claude status line."""

import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

from .store import Store


class SetupError(Exception):
    """An actionable message safe to display without printing settings."""


def _unique_settings(pairs: list[tuple[str, object]]) -> dict:
    settings = dict(pairs)
    if len(settings) != len(pairs):
        raise ValueError("duplicate settings key")
    return settings


def _write_private(path: Path, data: bytes, *, executable: bool = False) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_bytes(data)
        temporary.chmod(0o700 if executable else 0o600)
        temporary.replace(path)


def _install(home: Path, settings_path: Path) -> None:
    hook = home / "claude-statusline.sh"
    command = {"type": "command", "command": shlex.quote(str(hook))}
    if settings_path.is_symlink() or hook.is_symlink():
        raise SetupError(
            "Refusing to replace a symlink. Configure the Claude status line manually."
        )
    try:
        previous = settings_path.read_bytes() if settings_path.exists() else b"{}"
        settings = json.loads(previous, object_pairs_hook=_unique_settings)
        if not isinstance(settings, dict):
            raise ValueError
        updated = json.dumps({**settings, "statusLine": command}, indent=2, allow_nan=False)
    except (ValueError, RecursionError):
        raise SetupError("Invalid Claude settings JSON. No hook was installed.") from None
    if "statusLine" in settings and settings["statusLine"] != command:
        raise SetupError(
            "Claude already has a custom statusLine. Kept it unchanged. See README.md."
        )
    script = Path(__file__).with_name(hook.name).read_bytes()
    if hook.exists() and "statusLine" not in settings and hook.read_bytes() != script:
        raise SetupError("Existing ~/.factory/claude-statusline.sh left unchanged. Check it first.")
    settings_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_private(hook, script, executable=True)
    if "statusLine" not in settings:
        if settings_path.exists() and settings_path.read_bytes() != previous:
            raise SetupError("Claude settings changed during installation. Try again.")
        _write_private(settings_path, (updated + "\n").encode())
    print("Installed the Claude quota status line.")


def initialize(home: Path, *, install_statusline: bool | None) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in ("logs", "logs/attempts", "quota"):
        (home / directory).mkdir(mode=0o700, exist_ok=True)
    config = home / "config.yaml"
    if not config.exists():
        example = Path(__file__).with_name("config.example.yaml").read_bytes()
        with config.open("xb") as stream:
            config.chmod(0o600)
            stream.write(example)
        print("Created ~/.factory/config.yaml. Set the model tiers before running agents.")
    else:
        print("Kept existing ~/.factory/config.yaml.")
    with Store(home / "factory.db"):
        pass
    print("Initialized the local database, logs and quota directory.")

    if install_statusline is None and sys.stdin.isatty():
        try:
            answer = input("Install the factory quota status line in Claude user settings? [y/N] ")
        except EOFError:
            answer = ""
        install_statusline = answer.strip().lower() in {"y", "yes"}
    if install_statusline:
        directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        if not directory.is_absolute():
            raise SetupError("Set CLAUDE_CONFIG_DIR to an absolute path.")
        _install(home, directory / "settings.json")
    else:
        print("Claude settings unchanged. Opt in later with factory init --install-statusline.")
