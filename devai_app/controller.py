"""The three Modal Functions: run a ticket turn, prepare the visx checkout and open a PR."""

from pathlib import Path
from typing import Any

import modal

from . import github
from .app import app, db, load, reviews, save
from .config import DEFAULT_TIMEOUT, TURN_TIMEOUT
from .sandboxes import UPSTREAM, collect_review, open_sandbox, run_agent, save_turn, snapshot_agent_image
from .state import AgentImage

SIZES = ("desktop", "mobile")


# GITHUB_TOKEN and GITHUB_REPO. Only Functions that publish receive it, never a Sandbox.
GITHUB = modal.Secret.from_name("airbnb-devai-github")


@app.function(timeout=DEFAULT_TIMEOUT, max_containers=1, schedule=modal.Cron("0 * * * *"))
def build_agent_image() -> dict[str, Any]:
    """Snapshot a new Agent Image if the visx commit or the builder Image changed."""
    builder_image = modal.Image.from_name("devai-visx:node24").build(app)
    head = github.latest_commit(UPSTREAM)
    previous: AgentImage | None = db.get("agent_image")
    if previous and (previous["head"], previous["builder_image"]) == (head, builder_image.object_id):
        return {"unchanged": head}
    db["agent_image"] = agent_image = snapshot_agent_image(builder_image)
    return agent_image


@app.function(timeout=TURN_TIMEOUT, secrets=[GITHUB])
def agent_turn(sid: str, prompt: str) -> None:
    """Run one instruction in the background. The turn ends as ready, or as failed with an error."""
    state = load(sid)
    try:
        sb = open_sandbox(state)
        save(state)
        run_agent(sb, state, prompt)
        entries = collect_review(sb, state)
        # One commit through the GitHub API, so Git never runs with the token.
        branch = f"devai/{sid}"
        github.commit(f"refs/heads/{branch}", f"feat: {state['title']}", entries, parent=state["head"])
        state.update(branch=branch, compare=github.compare_url(branch))
        save_turn(sb, state["head"])
        state["status"] = "ready"
    except Exception as exc:  # noqa: BLE001 - the developer reads the failure in devai status
        state.update(status="failed", error=str(exc) or type(exc).__name__)
    save(state)


@app.function(secrets=[GITHUB], volumes={"/reviews": reviews.with_mount_options(read_only=True)})
def pr(sid: str, summary: str = "") -> str:
    """Open a PR for the ready session's branch, with its checks and screenshots."""
    state = load(sid)
    if state["status"] != "ready":
        raise ValueError("Wait for a ready change. Check devai status.")
    # Only the developer's summary is published, never Claude's output.
    body = f"{summary.strip()}\n\n### Checks\n\n- `git diff --check` passed against the starting commit.".lstrip()
    for size, result in state["checks"].items():
        body += f"\n- {size.title()} · {result['detail']}"
    # A ref outside refs/heads/ keeps the PNGs out of the feature diff.
    reviews.reload()
    images = {f"{size}.png": (Path("/reviews") / sid / f"{size}.png").read_bytes() for size in SIZES}
    for name, url in github.upload_images(f"refs/devai/evidence/{sid}", images).items():
        body += f"\n\n### [{name.removesuffix('.png').title()}]({url})\n\n![{name}]({url}?raw=true)"
    state.update(status="completed", pr=github.open_pr(f"feat: {state['title']}", state["branch"], body))
    save(state)
    return state["pr"]
