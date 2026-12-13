#!/bin/bash
# Standalone after installation. Claude sends the entire session summary on stdin.
# Isolate Python from the current checkout. Never echo or cache the raw summary.
set -eu
umask 077
exec python3 -I -S -c '
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def update():
    limits = json.load(sys.stdin).get("rate_limits")
    if not limits:
        return
    windows = {}
    display = []
    for name, label in (("five_hour", "5h"), ("seven_day", "7d")):
        window = limits.get(name)
        if window is None:
            continue
        used = window.get("used_percentage")
        if type(used) not in (int, float) or not 0 <= used <= 100:
            return
        windows[name] = {"used_percentage": used}
        reset = window.get("resets_at")
        if reset is not None:
            if type(reset) not in (int, float):
                return
            datetime.fromtimestamp(reset, timezone.utc)
            windows[name]["resets_at"] = reset
        display.append(f"{label} {used:g}%")
    if not windows:
        return

    directory = Path.home() / ".factory" / "quota"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as stage:
        cache = Path(stage) / "claude.json"
        cache.write_text(json.dumps({"rate_limits": windows}, allow_nan=False))
        os.replace(cache, directory / cache.name)
    print("Used " + " | ".join(display))


try:
    update()
except (AttributeError, ValueError, TypeError, OverflowError, RecursionError, OSError):
    pass  # Keep the previous reading and its observation time on bad input.
'
