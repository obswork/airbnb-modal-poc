from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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
        "branch": "devai/sid",
        "fork": None,
        "base_image": "base",
        "prepared_head": "head",
        "prepared_baseline": "/baseline",
        "created_at": 0,
        "started_at": 0,
        "view": "home",
        "status": "running",
        "head": "head",
        "sandbox_id": "sandbox",
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(c, "db", Records())
    monkeypatch.setattr(c, "reviews", Mock())
    monkeypatch.setattr(c, "GitHub", Mock())
    monkeypatch.setattr(
        c.modal.Sandbox, "create", Mock(side_effect=AssertionError("No live sandbox in tests"))
    )


@pytest.mark.parametrize(
    "errors,patch,previous,published,fork,expected",
    [
        ([], b"new", b"", None, None, "awaiting_review"),
        ([], b"new", b"", None, "private/repo", "awaiting_publish"),
        (["check failed"], b"new", b"old", None, "private/repo", "awaiting_review"),
        (["check failed"], b"old", b"old", None, None, "failed"),
        ([], b"", b"", None, None, "failed"),
        ([], b"", b"old", "published", "private/repo", "awaiting_publish"),
    ],
)
def test_turn_outcome_preserves_partial_changes(state, errors, patch, previous, published, fork, expected):
    state.update(patch=patch, published=published, fork=fork)
    c.finish_turn(state, errors.copy(), previous)
    assert state["status"] == expected
    assert state["patch"] == patch
    assert state["passed"] == (not errors and expected != "failed")


def test_matching_baseline_avoids_recapture(state, monkeypatch):
    capture = Mock()
    monkeypatch.setattr(c, "capture", capture)
    c.ensure_baseline(Mock(), state)
    assert state["baseline"] == "/baseline"
    capture.assert_not_called()


def test_changed_head_captures_and_commits_before_advertising_baseline(state, monkeypatch):
    state["head"] = "changed"
    monkeypatch.setattr(c, "wait_for_page", Mock())
    monkeypatch.setattr(c, "capture", Mock())
    c.reviews.commit.side_effect = lambda: "baseline" not in state or pytest.fail("Published too early")
    c.ensure_baseline(Mock(), state)
    assert state["baseline"] == "/reviews/sid/before"
    c.capture.assert_called_once()
    c.reviews.commit.assert_called_once()


def test_worker_checkpoints_before_checks_and_preserves_edits_on_failure(state, monkeypatch):
    c.db["session:sid"] = state
    sb = Mock()
    sb.poll.return_value = None
    monkeypatch.setattr(c.modal.Sandbox, "from_id", lambda _: sb)
    events = []
    monkeypatch.setattr(c, "ensure_baseline", lambda *a: events.append("baseline"))
    monkeypatch.setattr(c, "run_agent", lambda *a: events.append("agent") or ["agent interrupted"])

    def checkpoint(sb, state):
        events.append("checkpoint")
        state.update(patch=b"partial", checkpoint="snapshot", commit="commit")

    def review(sb, state, errors):
        events.append("review")
        raise ValueError("broken page")

    monkeypatch.setattr(c, "checkpoint", checkpoint)
    monkeypatch.setattr(c, "collect_review", review)
    c.agent_turn.local("sid", "change")
    result = c.db["session:sid"]
    assert events == ["baseline", "agent", "checkpoint", "review"]
    assert result["patch"] == b"partial"
    assert result["checkpoint"] == "snapshot"
    assert result["status"] == "awaiting_review"
    assert not result["passed"]
    c.GitHub.assert_not_called()


def test_stopped_ticket_is_not_recreated_during_startup(state, monkeypatch):
    del state["sandbox_id"]
    c.db["session:sid"] = state
    sb = Mock()

    def restore(state):
        del c.db["session:sid"]
        return sb

    monkeypatch.setattr(c, "restore_workspace", restore)
    c.agent_turn.local("sid", "change")
    assert "session:sid" not in c.db
    sb.terminate.assert_called_once()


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
