"""A small GitHub client for one repository, set by GITHUB_REPO and GITHUB_TOKEN in the environment."""

import base64
import json
import os
import urllib.error
import urllib.request


def request(method: str, path: str, **body):
    """Call the repository's REST API and return the decoded response."""
    repo = os.environ["GITHUB_REPO"]
    if repo.lower().startswith("airbnb/"):
        raise ValueError("Publishing to Airbnb is disabled")
    call = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}"},
    )
    with urllib.request.urlopen(call, timeout=30) as response:
        return json.load(response)


def latest_commit(repo: str) -> str:
    """Return the commit at the tip of a public repository's default branch."""
    call = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/commits/HEAD",
        headers={"Accept": "application/vnd.github.sha"},
    )
    with urllib.request.urlopen(call, timeout=30) as response:
        return response.read().decode()


def commit(ref: str, message: str, entries: list[dict], parent: str | None = None) -> str:
    """Create one commit from tree entries, point the ref at it and return its SHA."""
    tree = {"tree": entries}
    if parent:
        tree["base_tree"] = request("GET", f"git/commits/{parent}")["tree"]["sha"]
    tree = request("POST", "git/trees", **tree)["sha"]
    parents = [parent] if parent else []
    sha = request("POST", "git/commits", message=message, tree=tree, parents=parents)["sha"]
    try:
        request("POST", "git/refs", ref=ref, sha=sha)
    except urllib.error.HTTPError as error:
        if error.code != 422:
            raise
        # The ref exists from an earlier turn.
        request("PATCH", f"git/{ref}", sha=sha, force=True)
    return sha


def upload_images(ref: str, images: dict[str, bytes]) -> dict[str, str]:
    """Commit the images to their own ref and return a URL for each."""
    entries = []
    for name, data in images.items():
        blob = request("POST", "git/blobs", content=base64.b64encode(data).decode(), encoding="base64")
        entries.append({"path": name, "type": "blob", "mode": "100644", "sha": blob["sha"]})
    sha = commit(ref, "docs: capture review images", entries)
    return {name: f"https://github.com/{os.environ['GITHUB_REPO']}/blob/{sha}/{name}" for name in images}


def compare_url(head: str, base: str = "master") -> str:
    """Return the page that shows a branch's changes against the base branch."""
    return f"https://github.com/{os.environ['GITHUB_REPO']}/compare/{base}...{head}"


def open_pr(title: str, head: str, body: str, base: str = "master") -> str:
    """Open a pull request and return its URL."""
    return request("POST", "pulls", title=title, head=head, base=base, body=body)["html_url"]
