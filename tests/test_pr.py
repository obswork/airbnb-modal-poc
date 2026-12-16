import urllib.error
from unittest.mock import Mock

import pytest

from devai_app import app as shared
from devai_app import controller as g
from devai_app import github

PR = "https://github.com/me/visx-private/pull/1"


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Point pr at a private target and record the GitHub API calls."""
    calls = []

    def request(method, path, **body):
        calls.append((method, path, body))
        return {"sha": "sha", "tree": {"sha": "tree"}, "html_url": PR}

    monkeypatch.setenv("GITHUB_REPO", "me/visx-private")
    monkeypatch.setattr(github, "request", request)
    monkeypatch.setattr(g, "reviews", Mock())
    (tmp_path / "sid").mkdir()
    for size in g.SIZES:
        (tmp_path / "sid" / f"{size}.png").write_bytes(b"png")
    monkeypatch.setattr(g, "Path", lambda root: tmp_path)
    state = {
        "sid": "sid",
        "title": "Label the bars",
        "status": "ready",
        "head": "head",
        "branch": "devai/sid",
        "checks": {"desktop": {"ok": True, "detail": "Labels fit."}},
    }
    monkeypatch.setattr(shared, "db", {"session:sid": state})
    return calls


def test_commit_pushes_one_commit_to_a_new_branch(calls):
    github.commit("refs/heads/devai/sid", "feat: label", [{"path": "a.tsx"}], parent="head")
    assert [(method, path) for method, path, _ in calls] == [
        ("GET", "git/commits/head"),
        ("POST", "git/trees"),
        ("POST", "git/commits"),
        ("POST", "git/refs"),
    ]
    assert calls[2][2]["parents"] == ["head"]
    assert calls[3][2]["ref"] == "refs/heads/devai/sid"
    assert (
        github.compare_url("devai/sid") == "https://github.com/me/visx-private/compare/master...devai/sid"
    )


def test_follow_up_replaces_the_branch_commit(calls, monkeypatch):
    record = github.request

    def request(method, path, **body):
        if (method, path) == ("POST", "git/refs"):
            raise urllib.error.HTTPError(path, 422, "Reference already exists", None, None)
        return record(method, path, **body)

    monkeypatch.setattr(github, "request", request)
    github.commit("refs/heads/devai/sid", "feat: again", [], parent="head")
    assert calls[-1] == ("PATCH", "git/refs/heads/devai/sid", {"sha": "sha", "force": True})


def test_pr_uploads_the_screenshots_then_opens_the_pr(calls):
    assert g.pr.local("sid", "Summary") == PR
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "git/blobs"),
        ("POST", "git/blobs"),
        ("POST", "git/trees"),
        ("POST", "git/commits"),
        ("POST", "git/refs"),
        ("POST", "pulls"),
    ]
    assert calls[-1][2]["head"] == "devai/sid"
    assert calls[-1][2]["title"] == "feat: Label the bars"
    body = calls[-1][2]["body"]
    assert body.startswith("Summary") and "Labels fit." in body and "desktop.png" in body
    state = shared.db["session:sid"]
    assert (state["status"], state["pr"]) == ("completed", PR)


def test_pr_needs_a_ready_session(calls):
    shared.db["session:sid"]["status"] = "failed"
    with pytest.raises(ValueError, match="ready"):
        g.pr.local("sid")
    assert not calls


def test_airbnb_target_is_refused(monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "airbnb/visx")
    with pytest.raises(ValueError, match="Airbnb"):
        github.request("GET", "git/commits/head")
