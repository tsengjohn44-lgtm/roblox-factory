"""Offline transport fixtures for the generated CI helper. Never use a real key or place."""

import importlib.util
import io
import json
import os
import urllib.error
from pathlib import Path
from unittest.mock import Mock

import pytest

from factory.adapters.base import load_adapter

ROOT = Path(__file__).parents[2]
TASK = "universes/11/places/22/versions/33/luau-execution-sessions/abc/tasks/123"


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    if name := os.environ.get("FACTORY_SAMPLE_DIR"):
        sample = (ROOT / name).resolve()
        assert (sample / "test.rbxl").is_file()
    else:
        sample = load_adapter("roblox").template_dir()
    helper = sample / "scripts/roblox-cloud-test.py"
    spec = importlib.util.spec_from_file_location("cloud_test", helper)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    engine = tmp_path / "candidate/tests/engine"
    engine.mkdir(parents=True)
    (engine / "run.luau").write_bytes((sample / "tests/engine/run.luau").read_bytes())
    binary = sample / "test.rbxl"
    Path("candidate/test.rbxl").write_bytes(binary.read_bytes() if binary.exists() else b"place")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("ROBLOX_TEST_API_KEY", "dummy-key")
    monkeypatch.setenv("ROBLOX_TEST_UNIVERSE_ID", "11")
    monkeypatch.setenv("ROBLOX_TEST_PLACE_ID", "22")
    monkeypatch.setattr(module.time, "sleep", Mock())
    monkeypatch.setattr(module.urllib.request, "build_opener", Mock())
    return module


def test_save_unpublished_binary_run_exact_revision_and_poll(cloud, capsys):
    replies = [
        {"path": "operations/op"},
        {"done": False},
        {"done": True, "response": {"revisionId": "33", "path": "assets/22", "isPublished": False}},
        {"path": TASK, "state": "QUEUED"},
        {"path": TASK, "state": "PROCESSING"},
        {"path": TASK, "state": "COMPLETE", "output": {"results": ["factory-engine-ok"]}},
    ]
    transport = cloud.urllib.request.build_opener.return_value.open
    transport.side_effect = [io.BytesIO(json.dumps(r).encode()) for r in replies]
    cloud.main()
    requests = [c.args[0] for c in transport.call_args_list]
    assert [r.get_method() for r in requests] == ["PATCH", "GET", "GET", "POST", "GET", "GET"]
    assert all(r.get_header("X-api-key") == "dummy-key" for r in requests)
    assert all(call.kwargs["timeout"] == 30 for call in transport.call_args_list)
    assert requests[0].full_url == "https://apis.roblox.com/assets/v1/assets/22"
    assert b'"published": false' in requests[0].data
    assert Path("candidate/test.rbxl").read_bytes() in requests[0].data
    assert requests[1].full_url == cloud.ASSETS + "operations/op"
    assert requests[3].full_url == (
        cloud.CLOUD + "universes/11/places/22/versions/33/luau-execution-session-tasks"
    )
    assert "factory-engine-ok" in json.loads(requests[3].data)["script"]
    assert requests[-1].full_url == cloud.CLOUD + TASK
    assert "dummy-key" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "name,value",
    [
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_EVENT_NAME", "push"),
        ("ROBLOX_TEST_API_KEY", ""),
        ("ROBLOX_TEST_UNIVERSE_ID", "../bad"),
        ("ROBLOX_TEST_PLACE_ID", "0"),
    ],
)
def test_no_request_without_ci_and_explicit_test_credentials(cloud, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(cloud.CloudError):
        cloud.main()
    cloud.urllib.request.build_opener.assert_not_called()


@pytest.mark.parametrize(
    "result",
    [
        {"path": "https://other.invalid/operation"},
        {"path": "operations/op", "done": True, "error": {"message": "private-value"}},
        {
            "path": "operations/op",
            "done": True,
            "response": {"revisionId": 2, "path": "assets/other"},
        },
        {
            "path": "operations/op",
            "done": True,
            "response": {"revisionId": 2, "path": "assets/22", "isPublished": True},
        },
    ],
)
def test_reject_unverified_save(cloud, result):
    cloud.request = Mock(return_value=result)
    with pytest.raises(cloud.CloudError) as err:
        cloud.main()
    assert "private-value" not in str(err.value)
    cloud.request.assert_called_once()


@pytest.mark.parametrize(
    "task",
    [
        {"path": TASK, "state": "FAILED", "error": {"message": "dummy-key"}},
        {"path": TASK, "state": "CANCELLED"},
        {"path": TASK, "state": "COMPLETE", "output": {"results": [False]}},
        {"path": TASK.replace("versions/33", "versions/34"), "state": "PROCESSING"},
        {"path": "//other.invalid", "state": "PROCESSING"},
    ],
)
def test_reject_invalid_execution(cloud, task):
    cloud.request = Mock(return_value=task)
    with pytest.raises(cloud.CloudError) as err:
        cloud.execute("11", "22", "33", "return true")
    assert "dummy-key" not in str(err.value)
    cloud.request.assert_called_once()


def test_bounded_polling_and_no_redirects_or_raw_http_errors(cloud, monkeypatch):
    monkeypatch.setattr(cloud.time, "monotonic", Mock(side_effect=[1, 500]))
    with monkeypatch.context() as patch:
        patch.setattr(cloud, "request", Mock(return_value={"path": TASK, "state": "QUEUED"}))
        with pytest.raises(cloud.CloudError, match="Timed out"):
            cloud.execute("11", "22", "33", "")
    with pytest.raises(cloud.CloudError, match="redirect"):
        cloud.NoRedirect().redirect_request()
    cloud.urllib.request.build_opener.return_value.open.side_effect = urllib.error.HTTPError(
        "url", 403, "dummy-key", {}, None
    )
    with pytest.raises(cloud.CloudError, match="HTTP 403") as err:
        cloud.request(cloud.CLOUD)
    assert "dummy-key" not in str(err.value)
