from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devai_app import workspace as ws


@pytest.fixture
def sandbox(monkeypatch):
    sb = Mock(object_id="sandbox")
    sb.snapshot_filesystem.return_value = SimpleNamespace(object_id="snapshot")
    monkeypatch.setattr(ws.modal.Image, "from_id", lambda image: image)
    monkeypatch.setattr(ws.modal.Sandbox, "create", Mock(return_value=sb))
    monkeypatch.setattr(ws, "prepare", Mock(return_value="head"))
    monkeypatch.setattr(ws, "shell", Mock())
    return sb


@pytest.mark.parametrize("cold", [False, True])
def test_new_workspace_prepares_then_restricts_network_before_start(sandbox, monkeypatch, cold):
    events = []
    ws.prepare.side_effect = lambda *a, **kw: events.append("prepare") or "head"
    sandbox.set_outbound_policy.side_effect = lambda *a: events.append("restrict")
    sandbox.stdin.write.side_effect = lambda *a: events.append("start")
    opened = ws.open_workspace("sid", "user", "runtime", cold=cold)
    assert events == ["prepare", "restrict", "start"]
    ws.prepare.assert_called_once_with(sandbox, clone=cold)
    assert opened.head == "head"
    assert opened.info["mode"] == ("cold" if cold else "base")
    assert opened.sandbox is sandbox
    assert ws.modal.Sandbox.create.call_args.kwargs["outbound_policy"] is ws.SETUP


def test_restore_keeps_git_base_and_never_runs_setup(sandbox):
    opened = ws.open_workspace("sid", "user", "base", checkpoint="checkpoint", head="original")
    assert opened.head == "original"
    assert opened.info["mode"] == "restore"
    ws.prepare.assert_not_called()
    ws.shell.assert_not_called()
    sandbox.set_outbound_policy.assert_not_called()
    kwargs = ws.modal.Sandbox.create.call_args.kwargs
    assert kwargs["image"] == "checkpoint"
    assert kwargs["outbound_policy"] is ws.INFERENCE


def test_failed_start_releases_sandbox(sandbox):
    ws.prepare.side_effect = RuntimeError("setup failed")
    with pytest.raises(RuntimeError):
        ws.open_workspace("sid", "user", "base")
    sandbox.terminate.assert_called_once()
    sandbox.stdin.write.assert_not_called()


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
    "runtime,cold,age,reuse",
    [
        ("runtime", False, 1, True),
        ("new", False, 1, False),
        ("runtime", True, 1, False),
        ("runtime", False, ws.MAX_BASE_REUSE_AGE + 1, False),
    ],
)
def test_base_reuse_policy(runtime, cold, age, reuse):
    previous = {"image": "old", "runtime": "runtime", "head": "head", "created": 0}
    assert (ws.reusable_base(previous, runtime, cold=cold, now=age) is not None) == reuse
