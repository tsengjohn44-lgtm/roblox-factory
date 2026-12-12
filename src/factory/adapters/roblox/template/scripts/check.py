"""Run the same checks in an isolated worktree and on a GitHub runner."""

import hashlib
import os
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Iterator
from pathlib import Path

REVISION = "44407cd2d568ea92ca78c136fc3c13b658ca7fe1"
DEFINITIONS = f"https://raw.githubusercontent.com/JohnnyMorganz/luau-lsp/{REVISION}/scripts/globalTypes.d.luau"
DIGEST = "e722cb7e0c4f50402f29c1d60d45fa9be107a5166627b0d3fa503c307df4069f"


def definitions() -> Path:
    cache = Path.home() / ".cache" / "factory"
    path = cache / f"{DIGEST}.d.luau"
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == DIGEST:
        return path
    with urllib.request.urlopen(DEFINITIONS, timeout=30) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ValueError("type definition checksum mismatch")
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        stream.write(data)
    Path(stream.name).replace(path)
    return path


def checks(repo: Path, *, verbose: bool = False) -> Iterator[tuple[str, bool]]:
    """Use fixed argv and keep credentials and git context out of test processes."""
    if any((repo / name).is_symlink() for name in ("sourcemap.json", "test.rbxl")):
        yield "Build output paths", False
        return
    try:
        types = definitions()
    except (OSError, ValueError):
        yield "Luau definitions", False
        return
    commands = {
        "StyLua": ["stylua", "--check", "src", "tests"],
        "Selene": ["selene", "src", "tests"],
        "Sourcemap": ["rojo", "sourcemap", "default.project.json", "-o", "sourcemap.json"],
        "Luau": [
            "luau-lsp",
            "analyze",
            f"--definitions=@roblox={types}",
            "--sourcemap=sourcemap.json",
            "src",
            "tests",
        ],
        "Lune": ["lune", "run", "tests/unit/run.luau"],
        "Rojo": ["rojo", "build", "default.project.json", "-o", "test.rbxl"],
    }
    keep = {"HOME", "USER", "PATH", "TMPDIR", "LANG", "LC_ALL", "SHELL"}
    env = {key: value for key, value in os.environ.items() if key in keep}
    for name, command in commands.items():
        if verbose:
            print(f"Running {name}", flush=True)
        try:
            result = subprocess.run(
                command,
                cwd=repo,
                timeout=120,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=None if verbose else subprocess.DEVNULL,
                stderr=None if verbose else subprocess.DEVNULL,
            )
            passed = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            passed = False
        yield name, passed
        if not passed:
            return


if __name__ == "__main__":
    for name, passed in checks(Path(__file__).resolve().parents[1], verbose=True):
        if not passed:
            sys.exit(f"{name} failed")
