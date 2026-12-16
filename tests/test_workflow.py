from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devai_app import app as shared
from devai_app import cli
from devai_app import controller as c
from devai_app import sandboxes as ws


class Records(dict):
    """A read returns a copy, as it does across worker processes."""

    def __getitem__(self, key):
        return deepcopy(super().__getitem__(key))

    def get(self, key, default=None):
        return deepcopy(super().get(key, default))

    def __setitem__(self, key, value):
        super().__setitem__(key, deepcopy(value))


@pytest.fixture
def state():
    return {
        "sid": "sid",
        "user": "user",
        "title": "task",
        "view": "home",
        "status": "running",
        "head": "head",
        "agent_image": "agent-image",
        "sandbox_id": "sandbox",
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    records = Records()
    monkeypatch.setattr(shared, "db", records)
    monkeypatch.setattr(c, "db", records)
    monkeypatch.setattr(ws, "db", records)
    monkeypatch.setattr(c, "reviews", Mock())
    monkeypatch.setattr(
        c.modal.Sandbox, "create", Mock(side_effect=AssertionError("No live sandbox in tests"))
    )


@pytest.fixture
def spawn(monkeypatch):
    """Stand in for the deployed agent_turn Function."""
    function = Mock()
    monkeypatch.setattr(cli.modal.Function, "from_name", lambda app, name: function)
    return function.spawn


@pytest.mark.parametrize("status,allowed", [("ready", True), ("failed", True), ("completed", False)])
def test_follow_up_starts_a_new_turn_from_ready_or_failed(state, spawn, status, allowed):
    state.update(status=status, error="old", checks={})
    c.save(state)
    if not allowed:
        with pytest.raises(SystemExit):
            cli.submit("again", "sid")
        return
    cli.submit("again", "sid")
    result = c.load("sid")
    assert result["status"] == "running"
    assert "error" not in result and "checks" not in result
    spawn.assert_called_once_with("sid", "again")


def test_submit_without_a_session_saves_a_ticket_and_starts_its_turn(spawn):
    sid = cli.submit("Label the bars\nDetails", user="me", view="bars")["sid"]
    record = c.load(sid)
    assert (record["status"], record["title"], record["view"]) == ("running", "Label the bars", "bars")
    spawn.assert_called_once_with(sid, "Label the bars\nDetails")


def test_new_ticket_starts_from_the_agent_image(state, monkeypatch):
    del state["head"], state["agent_image"], state["sandbox_id"]
    c.db["agent_image"] = {"image": "fresh", "head": "latest", "builder_image": "builder"}
    opened = Mock(return_value=Mock(object_id="new"))
    monkeypatch.setattr(ws, "start_sandbox", opened)
    ws.open_sandbox(state)
    opened.assert_called_once_with("sid", "user", "fresh")
    assert (state["head"], state["agent_image"], state["sandbox_id"]) == ("latest", "fresh", "new")


def test_follow_up_reuses_the_live_sandbox(state, monkeypatch):
    sb = Mock(poll=Mock(return_value=None))
    monkeypatch.setattr(c.modal.Sandbox, "from_id", lambda sandbox_id: sb)
    assert ws.open_sandbox(state) is sb


def test_follow_up_restores_the_last_ready_turn_once_the_sandbox_has_ended(state, monkeypatch):
    monkeypatch.setattr(c.modal.Sandbox, "from_id", lambda sandbox_id: Mock(poll=Mock(return_value=0)))
    opened = Mock(return_value=Mock(object_id="restored"))
    monkeypatch.setattr(ws, "start_sandbox", opened)
    monkeypatch.setattr(ws, "shell", Mock())
    ws.open_sandbox(state)
    # The same Agent Image, then the saved change and transcript from the Volume.
    opened.assert_called_once_with("sid", "user", "agent-image")
    restore = ws.shell.call_args.args[1]
    assert "git apply --index /reviews/change.patch" in restore and "/reviews/claude" in restore
    assert (state["head"], state["sandbox_id"]) == ("head", "restored")


@pytest.fixture
def turn(state, monkeypatch):
    """Record the order of the turn's steps against a live Sandbox."""
    c.save(state)
    monkeypatch.setattr(c, "open_sandbox", lambda state: Mock())
    events = []
    for step in ("run_agent", "collect_review", "save_turn"):
        monkeypatch.setattr(c, step, lambda *a, step=step: events.append(step))
    monkeypatch.setattr(c.github, "commit", lambda ref, *a, **k: events.append(ref))
    monkeypatch.setattr(c.github, "compare_url", lambda branch: "compare")
    return events


def test_turn_runs_its_steps_in_order_and_ends_ready(turn):
    c.agent_turn.local("sid", "change")
    assert turn == ["run_agent", "collect_review", "refs/heads/devai/sid", "save_turn"]
    result = c.load("sid")
    assert result["status"] == "ready"
    assert (result["branch"], result["compare"]) == ("devai/sid", "compare")


def test_failing_step_fails_the_turn_with_its_error(turn, monkeypatch):
    monkeypatch.setattr(c, "collect_review", Mock(side_effect=RuntimeError("Browser checks failed")))
    c.agent_turn.local("sid", "change")
    result = c.load("sid")
    assert result["status"] == "failed"
    assert "Browser checks failed" in result["error"]


def test_failing_step_pushes_nothing(turn, monkeypatch):
    monkeypatch.setattr(c, "collect_review", Mock(side_effect=RuntimeError("Browser checks failed")))
    c.agent_turn.local("sid", "change")
    assert turn == ["run_agent"]


def test_empty_change_is_not_ready(state, monkeypatch):
    monkeypatch.setattr(ws, "shell", Mock(return_value=""))
    with pytest.raises(RuntimeError, match="No changes"):
        ws.collect_review(Mock(), state)


@pytest.mark.parametrize(
    "head,builder,rebuilt",
    [("head", "builder", False), ("moved", "builder", True), ("head", "replaced", True)],
)
def test_build_only_when_the_commit_or_builder_image_changed(monkeypatch, head, builder, rebuilt):
    c.db["agent_image"] = {"image": "old", "head": "head", "builder_image": "builder"}
    image = SimpleNamespace(object_id=builder)
    monkeypatch.setattr(c.modal.Image, "from_name", lambda _: SimpleNamespace(build=lambda _: image))
    monkeypatch.setattr(c.github, "latest_commit", lambda repo: head)
    snapshot = Mock(return_value={"image": "new", "head": head, "builder_image": builder})
    monkeypatch.setattr(c, "snapshot_agent_image", snapshot)
    result = c.build_agent_image.local()
    assert snapshot.called == rebuilt
    assert result == (snapshot.return_value if rebuilt else {"unchanged": "head"})
    assert c.db["agent_image"]["image"] == ("new" if rebuilt else "old")
