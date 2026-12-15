from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devai_app import sandboxes as ws


@pytest.fixture
def sandbox(monkeypatch):
    sb = Mock(object_id="sandbox")
    sb.snapshot_filesystem.return_value = SimpleNamespace(object_id="snapshot")
    monkeypatch.setattr(ws.modal.Image, "from_id", lambda image: image)
    monkeypatch.setattr(ws.modal.Sandbox, "create", Mock(return_value=sb))
    monkeypatch.setattr(ws, "prepare", Mock(return_value="head"))
    monkeypatch.setattr(ws, "shell", Mock())
    return sb


@pytest.mark.parametrize("image", ["base", "checkpoint"])
def test_ticket_sandbox_starts_restricted_and_never_runs_setup(sandbox, image):
    assert ws.start_sandbox("sid", "user", image) is sandbox
    ws.prepare.assert_not_called()
    ws.shell.assert_not_called()
    sandbox.set_outbound_policy.assert_not_called()
    kwargs = ws.modal.Sandbox.create.call_args.kwargs
    assert kwargs["image"] == image
    assert kwargs["outbound_policy"] is ws.INFERENCE


def test_only_the_build_sandbox_gets_setup_access(sandbox):
    ws.snapshot_base(SimpleNamespace(object_id="runtime"), None)
    ws.prepare.assert_called_once_with(sandbox, clone=True)
    assert ws.modal.Sandbox.create.call_args.kwargs["outbound_policy"] is ws.SETUP
    sandbox.set_outbound_policy.assert_not_called()


@pytest.mark.parametrize(
    "age,head,expected",
    [(86399, "head", False), (86400, "head", True), (1, "changed", True)],
)
def test_snapshot_age_and_upstream_changes(sandbox, monkeypatch, age, head, expected):
    monkeypatch.setattr(ws.time, "time", lambda: 100000)
    ws.prepare.return_value = head
    previous = {"image": "old", "runtime": "runtime", "head": "head", "created": 100000 - age}
    result = ws.snapshot_base(SimpleNamespace(object_id="runtime"), previous)
    assert (result is not None) == expected
    assert sandbox.snapshot_filesystem.called == expected
    sandbox.terminate.assert_called_once()


@pytest.mark.parametrize(
    "runtime,age,reuse",
    [("runtime", 1, True), ("new", 1, False), ("runtime", ws.MAX_BASE_REUSE_AGE + 1, False)],
)
def test_base_reuse_policy(runtime, age, reuse):
    previous = {"image": "old", "runtime": "runtime", "head": "head", "created": 0}
    assert (ws.reusable_base(previous, runtime, now=age) is not None) == reuse
