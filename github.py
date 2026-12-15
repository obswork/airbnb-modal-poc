"""Authenticate with GitHub and publish reviewed changes to a private visx copy."""

import json
import os
import re
import time
from pathlib import Path

import modal

from app import DevAIError, app, db, reviews, screenshots
from state import Session

# These are public identifiers supplied at deployment. The access token never goes into configuration.
GITHUB = {
    key: os.getenv(key, "")
    for key in (
        "DEVAI_GITHUB_CLIENT_ID",
        "DEVAI_GITHUB_REPO",
        "DEVAI_GITHUB_REPO_ID",
        "DEVAI_GITHUB_USER",
    )
}


# A Modal class groups Functions that share a container. Keep one publisher warm between
# turns so its login can stay in memory. If the container exits, run devai login again.
@app.cls(
    image=modal.Image.debian_slim().pip_install("httpx==0.28.1").add_local_python_source("app", "state"),
    env=GITHUB,
    max_containers=1,
    scaledown_window=1200,
    timeout=960,
    volumes={"/reviews": reviews.with_mount_options(read_only=True)},
)
class GitHub:
    """Publish to one private repository for one developer per deployment."""

    token = ""
    target = GITHUB["DEVAI_GITHUB_REPO"]
    user = GITHUB["DEVAI_GITHUB_USER"]

    def request(self, method: str, path: str, **body):
        """Call GitHub directly. Never run the checkout's scripts or Git hooks with credentials."""
        import httpx

        if not self.token:
            raise DevAIError("Run devai login first")
        url = f"https://api.github.com/repos/{self.target}/{path}".rstrip("/")
        if path == "user":
            url = "https://api.github.com/user"
        headers = {"Authorization": f"Bearer {self.token}"}
        if path.startswith("compare/"):
            headers["Accept"] = "application/vnd.github.diff"
        response = httpx.request(method, url, headers=headers, json=body or None, timeout=30)
        if response.status_code == 401:
            self.token = ""
            raise DevAIError("GitHub login expired. Run devai login again.")
        if not response.is_success:
            raise DevAIError(f"GitHub {method} {path} returned HTTP {response.status_code}")
        if path.startswith("compare/"):
            return response.content
        return response.json()

    def verify(self) -> None:
        """Check the repository ID as well as the name in case the private copy gets replaced."""
        repo = self.request("GET", "")
        if (
            repo["id"] != int(GITHUB["DEVAI_GITHUB_REPO_ID"])
            or not repo["private"]
            or repo["full_name"] != self.target
            or repo["default_branch"] != "master"
        ):
            raise DevAIError("Expected the configured private repository with master as its default branch")

    @modal.method()
    def login(self):
        """Send the human verification prompt to the CLI and keep the OAuth exchange here."""
        import httpx

        if not all(GITHUB.values()) or not re.fullmatch(r"[\w-]+/[\w.-]+", self.target):
            raise ValueError("Configure the GitHub App and private repository before deploying")
        if self.target.lower().startswith("airbnb/"):
            raise ValueError("Publishing to Airbnb is disabled")

        client_id = GITHUB["DEVAI_GITHUB_CLIENT_ID"]
        with httpx.Client(
            base_url="https://github.com/login/", headers={"Accept": "application/json"}
        ) as oauth:
            challenge = oauth.post("device/code", data={"client_id": client_id}).raise_for_status().json()
            exchange = {
                "client_id": client_id,
                "device_code": challenge["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "repository_id": GITHUB["DEVAI_GITHUB_REPO_ID"],
            }
            interval = challenge["interval"]
            deadline = time.monotonic() + challenge["expires_in"]
            yield challenge["user_code"]
            while time.monotonic() + interval < deadline:
                time.sleep(interval)
                response = oauth.post("oauth/access_token", data=exchange)
                if not response.is_success:
                    raise ValueError("GitHub device authorization failed")
                result = response.json()
                if result.get("error") == "authorization_pending":
                    continue
                if result.get("error") == "slow_down":
                    interval = result.get("interval", interval + 5)
                    continue
                if "access_token" not in result:
                    break
                self.token = result.pop("access_token")
                del result  # We never refresh or persist a login.
                try:
                    if self.request("GET", "user")["login"] != self.user:
                        raise ValueError(f"Sign in as {self.user}")
                    self.verify()
                except Exception:
                    self.token = ""
                    raise
                yield f"Signed in as {self.user} for {self.target}"
                return
        raise ValueError("GitHub login denied or expired")

    @modal.method()
    def logout(self) -> None:
        """Forget the in-memory token. Revocation is a separate action in GitHub settings."""
        self.token = ""

    def session(self, sid: str) -> Session:
        """Check the current target and base before accessing a publishing session."""
        state = db["session:" + sid]
        if not re.fullmatch(r"[a-f0-9]{16}", sid) or state["branch"] != f"devai/{sid}":
            raise ValueError("Invalid session branch")
        if not self.target or state["fork"] != self.target or state["github_user"] != self.user:
            raise ValueError("No matching publishing configuration. Use devai pull.")
        self.verify()
        if self.request("GET", "git/ref/heads/master")["object"]["sha"] != state["head"]:
            raise DevAIError(
                "Private master differs from the starting commit. Check the mirror before publishing."
            )
        return state

    def ref_sha(self, ref: str) -> str | None:
        """Find the exact Git ref among GitHub’s prefix matches."""
        for match in self.request("GET", f"git/matching-refs/{ref}"):
            if match["ref"] == f"refs/{ref}":
                return match["object"]["sha"]
        return None

    @modal.method()
    def publish(self, sid: str) -> str:
        """Create or advance a session branch from the checkpointed changes."""
        state = self.session(sid)
        if state["status"] != "awaiting_publish" or not state["passed"]:
            raise ValueError("No pending changes to publish")
        branch, base = state["branch"], state["head"]
        published = state.get("published")
        reviews.reload()
        entries = json.loads((Path("/reviews") / sid / state["commit"] / "changes.json").read_text())
        for entry in entries:
            if any(part.lower() in {".git", ".github", ".", "..", ""} for part in entry["path"].split("/")):
                raise DevAIError("Cannot publish a protected or invalid path. Use devai pull.")
        # Cumulative changes are relative to the base. Commits follow the last publish.
        tree = self.request("GET", f"git/commits/{base}")["tree"]["sha"]
        if entries:
            tree = self.request("POST", "git/trees", base_tree=tree, tree=entries)["sha"]
        # A lost response may mean GitHub already updated the ref. Accept only a
        # matching tree on the expected parent, never overwrite someone else's commit.
        ref = f"heads/{branch}"
        head = self.ref_sha(ref)
        retry = head != published
        if not retry:
            commit = self.request(
                "POST",
                "git/commits",
                tree=tree,
                parents=[published or base],
                message=f"feat: {state['title']}",
            )
            head = commit["sha"]
            if published:
                self.request("PATCH", f"git/refs/{ref}", sha=head, force=False)
            if not published:
                self.request("POST", "git/refs", ref=f"refs/{ref}", sha=head)
        if not head:
            raise DevAIError("Published branch is missing")
        if retry:
            remote = self.request("GET", f"git/commits/{head}")
            parents = [parent["sha"] for parent in remote["parents"]]
            if remote["tree"]["sha"] != tree or parents != [published or base]:
                raise DevAIError("Unexpected remote branch change. Inspect the branch before retrying.")
        state.update(status="awaiting_review", published=head, error=None, published_at=time.time())
        db["session:" + sid] = state
        return head

    @modal.method()
    def diff(self, sid: str) -> bytes:
        """Review the published commit, whose SHA differs from the Sandbox commit."""
        state = self.session(sid)
        if state["status"] != "awaiting_review" or not state["passed"]:
            raise ValueError("Wait for a completed turn with passing checks")
        patch = self.request("GET", f"compare/{state['head']}...{state['published']}")
        # A follow-up may start while GitHub computes the diff. A separate receipt
        # cannot overwrite its running state. A receipt is valid for one turn only.
        db["reviewed:" + sid] = (state["started_at"], state["published"])
        return patch

    def publish_images(self, sid: str, images: dict[str, bytes]) -> str:
        """Return a separate commit for the PNGs so they stay out of the feature diff."""
        import base64

        # A ref keeps the images reachable. Outside refs/heads/ it doesn't create
        # a second branch that GitHub offers to turn into a pull request.
        ref = f"devai/evidence/{sid}"
        existing = self.ref_sha(ref)
        if existing:
            return existing

        entries = []
        for name, data in images.items():
            encoded = base64.b64encode(data).decode()
            blob = self.request("POST", "git/blobs", content=encoded, encoding="base64")
            entries.append({"path": name, "type": "blob", "mode": "100644", "sha": blob["sha"]})
        tree = self.request("POST", "git/trees", tree=entries)
        commit = self.request(
            "POST",
            "git/commits",
            message=f"docs: capture review images for {sid}",
            tree=tree["sha"],
            parents=[],
        )
        self.request("POST", "git/refs", ref=f"refs/{ref}", sha=commit["sha"])
        return commit["sha"]

    @modal.method()
    def pr(self, sid: str, summary: str = "") -> str:
        """Publish one reviewed PR. On retry, repair the existing PR's screenshots."""
        state = self.session(sid)
        if state["status"] == "completed":
            return state["pr"]
        if state["status"] != "awaiting_review" or not state["patch"] or not state.get("evidence"):
            raise ValueError("Wait for a completed change")
        if not state["passed"]:
            raise ValueError("Fix failed browser checks with devai revise before opening a PR")
        head = state.get("published")
        if not head or db.get("reviewed:" + sid) != (state["started_at"], head):
            raise ValueError("Review the latest published commit with devai diff first")
        branch = state["branch"]
        if self.request("GET", f"git/ref/heads/{branch}")["object"]["sha"] != head:
            raise ValueError("Remote branch changed since review")

        # Create the PR first so failed uploads can be retried without opening a second PR.
        # Only publish developer-supplied prose. Claude's response can contain private working notes.
        body = f"{summary.strip()}\n\n### Checks\n\n- `git diff --check` passed against the starting commit.".lstrip()
        for size, result in state["checks"].items():
            body += f"\n- {size.title()} · {result['detail']}"
        existing = self.request("GET", f"pulls?head={self.target.split('/')[0]}:{branch}&base=master")
        pr = next(iter(existing), None)
        if not pr:
            pr = self.request("POST", "pulls", title=state["title"], head=branch, base="master", body=body)
        if pr["head"]["sha"] != head or pr["user"]["login"] != self.user:
            raise ValueError("Unexpected PR author or head")
        state["pr"] = pr["html_url"]
        db["session:" + sid] = state
        images = screenshots(state)
        revision = self.publish_images(sid, images)
        for name in images:
            url = f"https://github.com/{self.target}/blob/{revision}/{name}"
            label = name.removesuffix(".png").replace("-", " ").title()
            body += f"\n\n### [{label}]({url})\n\n![{name}]({url}?raw=true)"
        pr = self.request("PATCH", f"pulls/{pr['number']}", body=body)
        if pr["body"] != body or pr["head"]["sha"] != head:
            raise ValueError("Check screenshot links and head on the existing PR")
        state["status"] = "completed"
        db["session:" + sid] = state
        return state["pr"]
