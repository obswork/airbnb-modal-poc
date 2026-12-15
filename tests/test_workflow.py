from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devai_app import app as shared
from devai_app import controller as c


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
        "sandbox_id": "sandbox",
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    records = Records()
    monkeypatch.setattr(shared, "db", records)
    monkeypatch.setattr(c, "db", records)
    monkeypatch.setattr(c, "reviews", Mock())
    monkeypatch.setattr(
        c.modal.Sandbox, "create", Mock(side_effect=AssertionError("No live sandbox in tests"))
    )


@pytest.mark.parametrize("status,allowed", [("ready", True), ("failed", True), ("completed", False)])
def test_revise_starts_a_new_turn_from_ready_or_failed(state, monkeypatch, status, allowed):
    state.update(status=status, error="old", checks={})
    c.save(state)
    monkeypatch.setattr(c, "agent_turn", Mock())
    if not allowed:
        with pytest.raises(ValueError):
            c.revise.local("sid", "again")
        return
    c.revise.local("sid", "again")
    result = c.load("sid")
    assert result["status"] == "running"
    assert "error" not in result and "checks" not in result
    c.agent_turn.spawn.assert_called_once_with("sid", "again")


def test_new_ticket_refreshes_base_before_starting_from_it(state, monkeypatch):
    del state["head"], state["sandbox_id"]
    events = []
    base = {"image": "fresh", "head": "latest", "created": 1, "runtime": "runtime", "baseline": "/b"}
    build = Mock(remote=lambda: events.append("build") or c.db.__setitem__("base:visx", base))
    monkeypatch.setattr(c, "build_base", build)
    opened = Mock(side_effect=lambda *a: events.append("open") or Mock(object_id="new"))
    monkeypatch.setattr(c, "start_sandbox", opened)
    c.open_sandbox(state)
    assert events == ["build", "open"]
    opened.assert_called_once_with("sid", "user", "fresh")
    assert (state["head"], state["baseline"], state["sandbox_id"]) == ("latest", "/b", "new")


def test_restore_keeps_git_base_and_skips_the_build(state, monkeypatch):
    state.update(checkpoint="checkpoint", baseline="/original")
    monkeypatch.setattr(c, "build_base", Mock(remote=Mock(side_effect=AssertionError("No build"))))
    opened = Mock(return_value=Mock(object_id="new"))
    monkeypatch.setattr(c, "start_sandbox", opened)
    c.open_sandbox(state)
    opened.assert_called_once_with("sid", "user", "checkpoint")
    assert (state["head"], state["baseline"]) == ("head", "/original")


@pytest.fixture
def turn(state, monkeypatch):
    """Record the order of the turn's steps against a live Sandbox."""
    c.save(state)
    monkeypatch.setattr(c, "live_sandbox", lambda state: Mock())
    events = []
    for step in ("run_agent", "checkpoint", "collect_review"):
        monkeypatch.setattr(c, step, lambda *a, step=step: events.append(step))
    return events


def test_turn_runs_its_steps_in_order_and_ends_ready(turn):
    c.agent_turn.local("sid", "change")
    result = c.load("sid")
    assert turn == ["run_agent", "checkpoint", "collect_review"]
    assert result["status"] == "ready"


def test_failing_step_fails_the_turn_and_keeps_the_checkpoint(turn, monkeypatch):
    monkeypatch.setattr(c, "checkpoint", lambda sb, state: state.update(checkpoint="snapshot"))
    monkeypatch.setattr(c, "collect_review", Mock(side_effect=RuntimeError("Browser checks failed")))
    c.agent_turn.local("sid", "change")
    result = c.load("sid")
    assert result["status"] == "failed"
    assert "Browser checks failed" in result["error"]
    assert result["checkpoint"] == "snapshot"


def test_stopped_ticket_is_not_written_back(turn, monkeypatch):
    monkeypatch.setattr(c, "run_agent", lambda *a: c.db.pop("session:sid"))
    c.agent_turn.local("sid", "change")
    assert "session:sid" not in c.db


def test_empty_patch_is_not_ready(state):
    state.update(patch=b"")
    with pytest.raises(RuntimeError, match="No changes"):
        c.collect_review(Mock(), state)


def test_sleep_keeps_the_session_and_stop_removes_it(state, monkeypatch):
    state.update(status="ready", checkpoint="snapshot")
    c.save(state)
    sb = Mock()
    monkeypatch.setattr(c, "live_sandbox", lambda state: sb)
    monkeypatch.setattr(c.modal.Image, "objects", Mock())
    c.sleep.local("sid")
    assert c.load("sid")["checkpoint"] == "snapshot"
    c.stop.local("sid")
    assert "session:sid" not in c.db
    assert sb.terminate.call_count == 2
    c.reviews.remove_file.assert_called_once_with("/sid", recursive=True)
    c.modal.Image.objects.delete.assert_called_once_with("snapshot")


def test_review_needs_a_ready_patch(state):
    state.update(patch=b"patch")
    c.save(state)
    with pytest.raises(ValueError):
        c.review.local("sid")
    c.save({**state, "status": "ready"})
    assert c.review.local("sid") == b"patch"


def test_base_is_published_only_after_baseline_success(monkeypatch):
    base = {"image": "new", "head": "head", "created": 1, "runtime": "runtime"}
    c.db["base:visx"] = {**base, "image": "old"}
    monkeypatch.setattr(
        c.modal.Image,
        "from_name",
        lambda _: SimpleNamespace(build=lambda _: SimpleNamespace(object_id="runtime")),
    )
    monkeypatch.setattr(c, "snapshot_base", lambda *a: base)
    monkeypatch.setattr(c, "capture_base_baseline", Mock(side_effect=ValueError("bad baseline")))
    with pytest.raises(ValueError):
        c.build_base.local()
    assert c.db["base:visx"]["image"] == "old"
