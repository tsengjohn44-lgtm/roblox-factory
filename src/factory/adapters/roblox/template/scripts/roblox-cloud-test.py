"""CI-only engine smoke test. Never publish a place or print credentials or API bodies.

Adapted from https://github.com/Roblox/place-ci-cd-demo (MIT, see ROBLOX-DEMO-LICENSE.txt).
Use the save-only Assets API and pin execution to the returned revision.
"""

import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# VERIFY: Check the save-only Assets endpoint and universe-places:write on the test universe.
ASSETS = "https://apis.roblox.com/assets/v1/"
# VERIFY: Confirm versioned Luau task paths and execution read/write scopes on the test place.
CLOUD = "https://apis.roblox.com/cloud/v2/"


class CloudError(Exception):
    """Only static diagnostics and status codes may cross this boundary."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise CloudError("Unexpected API redirect")


def request(url, *, data=None, method="GET", content_type="application/json"):
    key = os.environ.get("ROBLOX_TEST_API_KEY", "").strip()
    if not key:
        raise CloudError("Missing the test-place API key")
    headers = {"x-api-key": key, "Content-Type": content_type, "Accept": "application/json"}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise CloudError(f"Open Cloud returned HTTP {exc.code}") from None
    if not isinstance(payload, dict):
        raise CloudError("Unexpected response format")
    return payload


def identifier(value):
    if not re.fullmatch("[1-9][0-9]*", str(value)):
        raise CloudError("Expected a positive numeric test ID or revision")
    return str(value)


def wait_until(deadline):
    if time.monotonic() >= deadline:
        raise CloudError("Timed out waiting for Open Cloud")
    time.sleep(3)


def save_revision(place, binary):
    boundary = secrets.token_hex(24)
    metadata = json.dumps({"assetId": int(place), "assetType": "Place", "published": False})
    prefix = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="request"\r\n'
        f"Content-Type: application/json\r\n\r\n{metadata}\r\n"
        f'--{boundary}\r\nContent-Disposition: form-data; name="fileContent"; '
        'filename="test.rbxl"\r\nContent-Type: application/octet-stream\r\n\r\n'
    )
    body = prefix.encode() + binary + f"\r\n--{boundary}--\r\n".encode()
    result = request(
        ASSETS + "assets/" + place,
        method="PATCH",
        data=body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    path = result.get("path", "")
    if not re.fullmatch(r"operations/[a-zA-Z0-9_-]+", path):
        raise CloudError("Invalid save operation path")
    deadline = time.monotonic() + 120
    while result.get("done") is not True:
        if "error" in result:
            raise CloudError("Saving the test revision failed")
        wait_until(deadline)
        result = request(ASSETS + path)
    saved = result.get("response", {})
    if (
        "error" in result
        or saved.get("path") != f"assets/{place}"
        or saved.get("isPublished", False) is not False
    ):
        raise CloudError("Could not confirm the unpublished test revision")
    return identifier(saved.get("revisionId"))


def execute(universe, place, revision, script):
    target = f"universes/{universe}/places/{place}/versions/{revision}/"
    task = request(
        CLOUD + target + "luau-execution-session-tasks",
        method="POST",
        data=json.dumps({"script": script, "timeout": "300s"}).encode(),
    )
    path = task.get("path", "")
    if not re.fullmatch(
        re.escape(target)
        + r"(?:luau-execution-sessions/[\w-]+/tasks/|luau-execution-session-tasks/)[\w-]+",
        path,
        re.ASCII,
    ):
        raise CloudError("Unexpected task path for this test revision")
    deadline = time.monotonic() + 330
    while task.get("state") in {"QUEUED", "PROCESSING"}:
        wait_until(deadline)
        task = request(CLOUD + path)
        if task.get("path") != path:
            raise CloudError("Task identity changed")
    if task.get("state") != "COMPLETE" or "error" in task:
        raise CloudError("Engine task failed or was cancelled")
    if task.get("output", {}).get("results") != ["factory-engine-ok"]:
        raise CloudError("Engine test did not return the success marker")


def main():
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_EVENT_NAME") != "pull_request"
    ):
        raise CloudError("This script runs only in test-place PR CI")
    universe = identifier(os.environ.get("ROBLOX_TEST_UNIVERSE_ID"))
    place = identifier(os.environ.get("ROBLOX_TEST_PLACE_ID"))
    binary = Path("candidate/test.rbxl").read_bytes()
    script = Path("candidate/tests/engine/run.luau").read_text(encoding="utf-8")
    if not binary or not script.strip():
        raise CloudError("Missing engine test inputs")
    revision = save_revision(place, binary)
    execute(universe, place, revision, script)
    print("Engine smoke test passed on an unpublished test revision")


if __name__ == "__main__":
    try:
        main()
    except CloudError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, AttributeError):
        sys.exit("Test input, transport or Open Cloud response was invalid")
