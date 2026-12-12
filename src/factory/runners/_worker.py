"""Private tmux entry point. Own the deadline even when the coordinator isn't polling."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import TextIO

from ..models import Outcome
from ..redaction import redact


def _capture(stream: TextIO, log: TextIO, patterns: list[str]) -> bool:
    limits = [re.compile(pattern) for pattern in patterns]
    matched = False
    in_key = False
    for line in stream:
        if "-----BEGIN " in line and "PRIVATE KEY-----" in line:
            in_key = True
            log.write("[REDACTED]\n")
        if in_key:
            if "-----END " in line and "PRIVATE KEY-----" in line:
                in_key = False
            continue
        matched = matched or any(pattern.search(line) for pattern in limits)
        log.write(redact(line))
    return matched


def _execute(directory: Path, request: dict, log: TextIO) -> Outcome:
    if not Path.cwd().samefile(request["worktree"]):
        raise RuntimeError("tmux started outside the job worktree")
    cancel = directory / "cancel"
    if cancel.exists():
        return "cancelled"
    deadline = time.monotonic() + request["timeout"]
    with (
        subprocess.Popen(
            request["argv"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        ) as process,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        try:
            output = pool.submit(_capture, process.stdout, log, request["patterns"])
            while process.poll() is None:
                if cancel.exists():
                    return "cancelled"
                if time.monotonic() >= deadline:
                    return "timeout"
                if output.done():
                    output.result()  # Propagate capture errors even if the CLI is still running.
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=0.05)
        finally:
            # Terminate descendants too, including any that kept the output pipe open.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        if output.result():
            return "limit"
        return "success" if process.returncode == 0 else "failure"


def main(directory: Path) -> None:
    request_file = directory / "request"
    request = json.loads(request_file.read_text(encoding="utf-8"))
    request_file.unlink()
    with Path(request["log"]).open("a", encoding="utf-8", buffering=1) as log:
        try:
            outcome = _execute(directory, request, log)
        except Exception as exc:
            # Exception messages may include argv, paths or private CLI output.
            log.write(f"Runner failed ({type(exc).__name__})\n")
            outcome = "failure"
    pending = directory / "pending"
    pending.write_text(outcome, encoding="utf-8")
    pending.replace(directory / "result")


if __name__ == "__main__":
    # Losing the window must unwind _execute's finally block and reap the agent group.
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(1))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    main(Path(sys.argv[1]))
