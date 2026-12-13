"""Operator commands for one foreground coordinator per factory home."""

import argparse
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .adapters.base import load_adapter, repository_adapter
from .config import Config, load_config
from .daemon import Daemon, roster, utc_now
from .doctor import doctor
from .github import GitHubClient
from .initialize import SetupError, initialize
from .metrics import Week, render_report
from .new_game import new_game
from .policies import build_policies
from .runners import RUNNERS
from .runners.base import cancel_workers
from .sensors import AgyUsageSensor, ClaudeStatuslineSensor, CodexSessionsSensor
from .store import Store
from .weekly import ReportError, weekly_pr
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
    sensor_types = {
        "claude": ClaudeStatuslineSensor,
        "codex": CodexSessionsSensor,
        "agy": AgyUsageSensor,
    }
    if config.agents.keys() - RUNNERS.keys():
        raise ValueError("unknown runner")
    runners, sensors = {}, []
    for name in config.agents:
        runners[name] = RUNNERS[name](config, repo, home=home)
        sensors.append(sensor_types[name](config))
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
        adapter=repository_adapter(repo),
    ).run()


def _metrics(args: argparse.Namespace, store: Store) -> None:
    now = utc_now()
    if args.command == "report":
        week = Week.containing(now) if args.week else None
        markdown = render_report(store, week=week)
        print(markdown, end="")
        if week:
            target, url = weekly_pr(Path.cwd(), week, markdown)
            print(f"\nWrote {target}")
            print(url or "This report is already on main.")
        return

    game = args.game
    if not re.fullmatch(r"(?:[\w-]+/)?[\w.-]+", game, re.ASCII) or game.split("/")[-1] in {
        ".",
        "..",
    }:
        raise ReportError(
            "Use the game identifier recorded by the coordinator, such as owner/game."
        )
    if args.command == "log-time":
        if not 0 < args.minutes < 2**63:
            raise ReportError("Enter a positive whole number of minutes.")
        store.log_time(game, args.minutes, now, " ".join(args.note))
        print(f"Recorded {args.minutes} minutes.")
    else:
        recorded = store.mark_published(game, now)
        print(f"Publication recorded locally at {recorded.isoformat()}.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser(
        "init", help="create local state and optionally install a Claude hook"
    )
    hooks = init.add_mutually_exclusive_group()
    hooks.add_argument(
        "--install-statusline",
        action="store_true",
        default=None,
        help="opt in to installing the factory quota status line in Claude user settings",
    )
    hooks.add_argument(
        "--no-statusline",
        dest="install_statusline",
        action="store_false",
        help="leave Claude settings untouched without prompting",
    )
    commands.add_parser("doctor", help="check coordinator setup, authentication and quota sources")
    report = commands.add_parser("report", help="print factory metrics from SQLite")
    report.add_argument(
        "--week",
        action="store_true",
        help="write the current UTC ISO week and open or update its report PR",
    )
    log_time = commands.add_parser("log-time", help="record hands-on time for a game")
    log_time.add_argument("game")
    log_time.add_argument("minutes", type=int)
    log_time.add_argument("note", nargs="*")
    published = commands.add_parser("mark-published", help="record the publication time locally")
    published.add_argument("game")
    create = commands.add_parser("new-game", help="scaffold a private game repository")
    create.add_argument("name")
    create.add_argument("--platform", required=True)
    create.add_argument("--dry-run", action="store_true", help="write the local tree only")
    create.add_argument(
        "--output-dir", type=Path, default=Path.cwd(), help="existing parent directory"
    )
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
        if args.command == "init":
            initialize(home, install_statusline=args.install_statusline)
            return 0
        if args.command == "doctor":
            return doctor(home)
        if args.command in {"pause", "resume", "stop"}:
            control(home, args.command)
            return 0
        if args.command in {"report", "log-time", "mark-published"}:
            with Store(home / "factory.db") as store:
                _metrics(args, store)
            return 0
        if args.command == "new-game":
            adapter = load_adapter(args.platform)
            target = new_game(
                args.name,
                adapter,
                args.output_dir,
                dry_run=args.dry_run,
                config=None if args.dry_run else load_config(home / "config.yaml"),
            )
            print("Local preview" if args.dry_run else "Private repository created", target)
            if args.dry_run:
                print("The preview uses @game-owner in CODEOWNERS. No remote was created.")
            print(adapter.setup_instructions(args.name))
            return 0
        config = load_config(home / "config.yaml")
        with Store(home / "factory.db") as store:
            if args.command == "run":
                run(args, config, store, home)
            else:
                display(config, store, home, status=args.command == "status")
    except KeyboardInterrupt:
        return 130
    except (ReportError, SetupError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except BlockingIOError:
        print("Another factory daemon is already running.", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        if args.command in {"report", "log-time", "mark-published"}:
            hint = (
                "Check the coordinator checkout, Git identity and GitHub access."
                if (args.command == "report" and args.week)
                else "Check the local factory database."
            )
            print(f"factory {args.command} failed ({type(exc).__name__}). {hint}", file=sys.stderr)
            return 1
        if args.command == "new-game":
            if isinstance(exc, FileExistsError):
                print("Destination already exists. Choose an unused game name.", file=sys.stderr)
                return 1
            print(
                f"Game setup failed ({type(exc).__name__}). Check the platform, game name "
                "and destination. For live creation inspect the private repo, branch "
                "protection and labels before retrying.",
                file=sys.stderr,
            )
            return 1
        print(
            f"factory {args.command} failed ({type(exc).__name__}). "
            "Check ~/.factory/config.yaml, controls and checkout.",
            file=sys.stderr,
        )
        return 1
    return 0
