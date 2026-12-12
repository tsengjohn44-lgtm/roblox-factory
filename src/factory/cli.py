"""Operator commands for one foreground coordinator per factory home."""

import argparse
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .config import Config, load_config
from .daemon import Daemon, roster, utc_now
from .github import GitHubClient
from .policies import build_policies
from .runners.agy import AgyRunner
from .runners.base import cancel_workers
from .runners.claude import ClaudeRunner
from .runners.codex import CodexRunner
from .sensors import AgyUsageSensor, ClaudeStatuslineSensor, CodexSessionsSensor
from .store import Store
from .worktrees import github_origin


def control(home: Path, command: str) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    pause, stop = home / "PAUSE", home / "STOP"
    if command == "resume":
        stop.unlink(missing_ok=True)
        pause.unlink(missing_ok=True)
        print("Resumed. Start factory run again if stopped.")
    elif command == "pause":
        pause.touch()
        print("Paused. Existing attempts may finish.")
    else:
        pause.touch()
        stop.touch()
        cancel_workers(home)
        print("Stop requested. Use factory resume before restarting.")


def _percent(value: float | None) -> str:
    return "unknown" if value is None else f"{value:g}%"


def display(config: Config, store: Store, home: Path, *, status: bool) -> None:
    now = utc_now()
    if status:
        if (home / "STOP").exists():
            print("Stopped")
        elif (home / "PAUSE").exists():
            print("Paused")
        counts = Counter(job.state for job in store.jobs())
        print("Jobs", " ".join(f"{state}={counts[state]}" for state in sorted(counts)) or "none")
    estimator = build_policies(config).estimator
    print("Agent\tState\t5h used\tWeek used\tFused left\t5h reset\tWeek reset\tBackoff\tProbe")
    for state in roster(config, store, now):
        raw = store.latest_reading(state.spec.name)
        print(
            state.spec.name,
            "idle" if state.idle else "busy",
            _percent(raw.used_pct_5h if raw else None),
            _percent(raw.used_pct_week if raw else None),
            _percent(estimator.remaining(state, now)),
            raw.resets_at_5h.isoformat() if raw and raw.resets_at_5h else "-",
            raw.resets_at_week.isoformat() if raw and raw.resets_at_week else "-",
            state.limited_until.isoformat()
            if state.limited_until and state.limited_until > now
            else "-",
            "cheap" if state.probe_required else "-",
            sep="\t",
        )


def run(args: argparse.Namespace, config: Config, store: Store, home: Path) -> None:
    if (home / "STOP").exists():
        raise ValueError("resume before restarting")
    repo = args.repo.resolve(strict=True)
    github = GitHubClient(github_origin(repo))
    providers = {
        "claude": (ClaudeRunner, ClaudeStatuslineSensor),
        "codex": (CodexRunner, CodexSessionsSensor),
        "agy": (AgyRunner, AgyUsageSensor),
    }
    if config.agents.keys() - providers.keys():
        raise ValueError("unknown runner")
    runners, sensors = {}, []
    for name in config.agents:
        runner, sensor = providers[name]
        runners[name] = runner(config, repo, home=home)
        sensors.append(sensor(config))
    Daemon(
        config,
        store,
        github,
        repo,
        runners,
        sensors,
        home=home,
        base=args.base,
        required_checks=args.required_check,
    ).run()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    commands = parser.add_subparsers(dest="command", required=True)
    foreground = commands.add_parser(
        "run", help="coordinate one local game checkout in the foreground"
    )
    foreground.add_argument(
        "--repo", type=Path, default=Path.cwd(), help="local game repository root"
    )
    foreground.add_argument("--base", default="main", help="target branch on origin")
    foreground.add_argument(
        "--required-check",
        action="append",
        default=[],
        help="required check name (repeatable, defaults to all observed checks)",
    )
    commands.add_parser("status", help="show job counts, agents and resets")
    commands.add_parser("quota", help="compare stored raw readings with current estimates")
    commands.add_parser("pause", help="suspend polling and new assignments")
    commands.add_parser("resume", help="clear the pause and stop flags")
    commands.add_parser("stop", help="stop polling and cancel factory agent windows")
    args = parser.parse_args(argv)
    home = Path.home() / ".factory"
    try:
        if args.command in {"pause", "resume", "stop"}:
            control(home, args.command)
            return 0
        config = load_config(home / "config.yaml")
        with Store(home / "factory.db") as store:
            if args.command == "run":
                run(args, config, store, home)
            else:
                display(config, store, home, status=args.command == "status")
    except KeyboardInterrupt:
        return 130
    except BlockingIOError:
        print("Another factory daemon is already running.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(
            f"factory {args.command} failed ({type(exc).__name__}). "
            "Check ~/.factory/config.yaml, controls and checkout.",
            file=sys.stderr,
        )
        return 1
    return 0
