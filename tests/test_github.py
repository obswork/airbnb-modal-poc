import json
from unittest.mock import Mock

import pytest

from devai_app import app as shared
from devai_app import github as g

PR = "https://github.com/me/visx-private/pull/1"


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Sign in to a configured private target and record the GitHub API calls."""
    publisher = g.GitHub._get_user_cls()
    calls = []

    def request(self, method, path, **body):
        calls.append((method, path, body))
        return {"sha": "sha", "tree": {"sha": "tree"}, "html_url": PR}

    monkeypatch.setattr(g, "GITHUB", dict.fromkeys(g.GITHUB, "configured"))
    monkeypatch.setattr(publisher, "target", "me/visx-private")
    monkeypatch.setattr(publisher, "request", request)
    monkeypatch.setattr(g, "reviews", Mock())
    monkeypatch.setattr(g, "screenshots", lambda state: {"after-desktop.png": b"png"})
    (tmp_path / "sid").mkdir()
    (tmp_path / "sid" / "changes.json").write_text(json.dumps([{"path": "a.tsx"}]))
    monkeypatch.setattr(g, "Path", lambda root: tmp_path)
    state = {
        "sid": "sid",
        "title": "Label the bars",
        "status": "ready",
        "head": "head",
        "checks": {"desktop": {"ok": True, "detail": "Labels fit."}},
    }
    monkeypatch.setattr(shared, "db", {"session:sid": state})
    return calls


def test_pr_pushes_one_commit_then_opens_the_pr(calls):
    assert g.GitHub().pr.local("sid", "Summary") == PR
    assert [(method, path) for method, path, _ in calls] == [
        ("GET", "git/commits/head"),
        ("POST", "git/trees"),
        ("POST", "git/commits"),
        ("POST", "git/refs"),
        ("POST", "git/blobs"),
        ("POST", "git/trees"),
        ("POST", "git/commits"),
        ("POST", "git/refs"),
        ("POST", "pulls"),
    ]
    assert calls[2][2]["parents"] == ["head"]
    assert calls[3][2]["ref"] == "refs/heads/devai/sid"
    body = calls[-1][2]["body"]
    assert body.startswith("Summary") and "Labels fit." in body and "after-desktop.png" in body
    state = shared.db["session:sid"]
    assert (state["status"], state["pr"]) == ("completed", PR)


def test_pr_needs_a_ready_session(calls):
    shared.db["session:sid"]["status"] = "failed"
    with pytest.raises(ValueError, match="ready"):
        g.GitHub().pr.local("sid")
    assert not calls


def test_airbnb_target_is_refused(calls, monkeypatch):
    monkeypatch.setattr(g.GitHub._get_user_cls(), "target", "airbnb/visx")
    with pytest.raises(ValueError, match="Airbnb"):
        g.GitHub().pr.local("sid")
    assert not calls


def test_unconfigured_deployment_points_to_pull(calls, monkeypatch):
    monkeypatch.setattr(g, "GITHUB", dict.fromkeys(g.GITHUB, ""))
    with pytest.raises(ValueError, match="devai pull"):
        g.GitHub().pr.local("sid")
    assert not calls
