"""Authenticate with GitHub and publish a reviewed change to a private visx copy."""

import base64
import json
import os
import time
from pathlib import Path

import modal

from .app import app, load, reviews, save
from .controller import screenshots

# These are public identifiers supplied at deployment. The access token never goes into configuration.
GITHUB = {key: os.getenv(key, "") for key in ("DEVAI_GITHUB_CLIENT_ID", "DEVAI_GITHUB_REPO")}


# A Modal class groups Functions that share a container. Keep one publisher warm between
# turns so its login can stay in memory. If the container exits, run devai login again.
@app.cls(
    image=modal.Image.debian_slim().pip_install("httpx==0.28.1"),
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

    def check_target(self) -> None:
        if not all(GITHUB.values()):
            raise ValueError("GitHub is not configured for this deployment. Use devai pull instead.")
        if self.target.lower().startswith("airbnb/"):
            raise ValueError("Publishing to Airbnb is disabled")

    def request(self, method: str, path: str, **body):
        """Call GitHub directly. Never run the checkout's scripts or Git hooks with credentials."""
        import httpx

        if not self.token:
            raise RuntimeError("Run devai login first")
        url = f"https://api.github.com/repos/{self.target}/{path}"
        headers = {"Authorization": f"Bearer {self.token}"}
        response = httpx.request(method, url, headers=headers, json=body or None, timeout=30)
        if not response.is_success:
            raise RuntimeError(f"GitHub {method} {path} returned HTTP {response.status_code}")
        return response.json()

    @modal.method()
    def login(self):
        """Send the human verification prompt to the CLI and keep the OAuth exchange here."""
        import httpx

        self.check_target()
        client_id = GITHUB["DEVAI_GITHUB_CLIENT_ID"]
        with httpx.Client(
            base_url="https://github.com/login/", headers={"Accept": "application/json"}
        ) as oauth:
            challenge = oauth.post("device/code", data={"client_id": client_id}).raise_for_status().json()
            exchange = {
                "client_id": client_id,
                "device_code": challenge["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            }
            interval = challenge["interval"]
            deadline = time.monotonic() + challenge["expires_in"]
            yield challenge["user_code"]
            while time.monotonic() + interval < deadline:
                time.sleep(interval)
                result = oauth.post("oauth/access_token", data=exchange).raise_for_status().json()
                if result.get("error") == "authorization_pending":
                    continue
                if result.get("error") == "slow_down":
                    interval = result.get("interval", interval + 5)
                    continue
                if "access_token" not in result:
                    raise ValueError(f"GitHub login failed: {result.get('error', 'no token returned')}")
                # The token stays in this container's memory. We never refresh or persist it.
                self.token = result["access_token"]
                yield f"Signed in for {self.target}"
                return
        raise ValueError("GitHub login code expired. Run devai login again.")

    def publish_images(self, sid: str, images: dict[str, bytes]) -> str:
        """Return a separate commit for the PNGs so they stay out of the feature diff."""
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
        # A ref keeps the images reachable. Outside refs/heads/ it doesn't create
        # a second branch that GitHub offers to turn into a pull request.
        self.request("POST", "git/refs", ref=f"refs/devai/evidence/{sid}", sha=commit["sha"])
        return commit["sha"]

    @modal.method()
    def pr(self, sid: str, summary: str = "") -> str:
        """Push the ready change as one commit on a new branch and open its PR."""
        self.check_target()
        state = load(sid)
        if state["status"] != "ready":
            raise ValueError("Wait for a ready change. Check devai status.")
        branch, base = f"devai/{sid}", state["head"]
        # Build the commit from the saved files. The publisher never runs Git or the checkout's scripts.
        reviews.reload()
        entries = json.loads((Path("/reviews") / sid / "changes.json").read_text())
        tree = self.request("GET", f"git/commits/{base}")["tree"]["sha"]
        tree = self.request("POST", "git/trees", base_tree=tree, tree=entries)["sha"]
        commit = self.request(
            "POST", "git/commits", tree=tree, parents=[base], message=f"feat: {state['title']}"
        )
        self.request("POST", "git/refs", ref=f"refs/heads/{branch}", sha=commit["sha"])

        # Only publish developer-supplied prose. Claude's response can contain private working notes.
        body = f"{summary.strip()}\n\n### Checks\n\n- `git diff --check` passed against the starting commit.".lstrip()
        for size, result in state["checks"].items():
            body += f"\n- {size.title()} · {result['detail']}"
        images = screenshots(state)
        revision = self.publish_images(sid, images)
        for name in images:
            url = f"https://github.com/{self.target}/blob/{revision}/{name}"
            label = name.removesuffix(".png").replace("-", " ").title()
            body += f"\n\n### [{label}]({url})\n\n![{name}]({url}?raw=true)"
        pr = self.request("POST", "pulls", title=state["title"], head=branch, base="master", body=body)
        state.update(status="completed", pr=pr["html_url"])
        save(state)
        return state["pr"]
