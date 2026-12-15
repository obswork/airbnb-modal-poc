"""Prepare visx, run coding sessions and save their review files."""

import json
import time
import uuid
from pathlib import Path
from typing import Any

import modal

from .app import app, db, load, reviews, save
from .sandbox.visx_checks import VIEWS
from .sandboxes import SERVER, reusable_base, shell, snapshot_base, start_sandbox, wait_for_page
from .state import PreparedBase, Session

# Every view is captured and checked at both sizes. The Sandbox runner sets their dimensions.
SIZES = ("desktop", "mobile")


# --- Ticket workflow ---


@app.function()
def start_session(*, prompt: str, user: str = "unknown", view: str = "home") -> dict[str, str]:
    """Save the ticket and dispatch its first turn in the background."""
    # The developer keeps this ID across restarts. Each replacement Sandbox gets its own ID.
    sid = uuid.uuid4().hex[:16]
    state: Session = {
        "sid": sid,
        "user": user,
        "title": prompt.strip().splitlines()[0][:90],
        "view": view,
        "status": "running",
    }
    save(state)
    agent_turn.spawn(sid, prompt)
    return {"sid": sid, "status": "running"}


@app.function(timeout=2400, volumes={"/reviews": reviews})
def agent_turn(sid: str, prompt: str) -> None:
    """Run one instruction in the background. The turn ends as ready, or as failed with an error."""
    state = load(sid)
    try:
        sb = live_sandbox(state) or open_sandbox(state)
        save(state)  # stop can now terminate the Sandbox while Claude works.
        run_agent(sb, state, prompt)
        checkpoint(sb, state)
        collect_review(sb, state)
        state["status"] = "ready"
    except Exception as exc:  # noqa: BLE001 - the developer reads the failure in devai status
        state.update(status="failed", error=str(exc) or type(exc).__name__)
    # devai stop removes the record. Don't write a stopped session back.
    if "session:" + sid in db:
        save(state)


# --- Turn steps ---


def live_sandbox(state: Session) -> modal.Sandbox | None:
    """Return the session's Sandbox if it is still running."""
    if state.get("sandbox_id"):
        sb = modal.Sandbox.from_id(state["sandbox_id"])
        # A Sandbox ID can outlast its process. poll() returns None while it is alive.
        if sb.poll() is None:
            return sb
    return None


def open_sandbox(state: Session) -> modal.Sandbox:
    """Start the session's Sandbox from its checkpoint, or a new ticket from the latest upstream commit."""
    image = state.get("checkpoint")
    if not image:
        # Fetch upstream in a setup Sandbox, never in the ticket's own. build_base runs in
        # one container, so parallel tickets share a rebuild when upstream has moved.
        build_base.remote()
        base: PreparedBase = db["base:visx"]
        # The build already captured before-images of this exact checkout.
        state.update(head=base["head"], baseline=base["baseline"])
        image = base["image"]
    sb = start_sandbox(state["sid"], state["user"], image)
    state["sandbox_id"] = sb.object_id
    return sb


def run_agent(sb: modal.Sandbox, state: Session, prompt: str) -> None:
    """Run Claude in the Sandbox, resuming the ticket's conversation, and save its result."""
    process = sb.exec(
        "python3",
        "-m",
        "sandbox.agent",
        prompt,
        state.get("agent_session_id", ""),
        env={"PYTHONPATH": "/opt/runner:/opt/agent"},
        timeout=600,
    )
    # Compile the first page while Claude works.
    wait_for_page(sb)
    output = process.stdout.read()
    code = process.wait()
    if code != 0:
        raise RuntimeError(f"Claude runner exited with status {code}")
    result = json.loads(output)
    state["result"] = result
    print(state["sid"], state["user"], result["model_usage"], result["cost_usd"])
    if not result["ok"]:
        raise RuntimeError("Claude stopped before completing the instruction")


def checkpoint(sb: modal.Sandbox, state: Session) -> None:
    """Save the cumulative patch and Claude transcript before any checks can fail."""
    # Stage, don't commit. The index pins the exact file contents under review, and the
    # only commit is the one the publisher later creates on GitHub.
    shell(sb, f"git add -A && git diff --cached --binary {state['head']} > /tmp/result.patch")
    patch = sb.filesystem.read_bytes("/tmp/result.patch")
    # The snapshot keeps the staged files and the transcript together for a later restore.
    image = sb.snapshot_filesystem()
    state.update(patch=patch, checkpoint=image.object_id)
    state.setdefault("agent_session_id", state["result"]["agent_session_id"])


def collect_review(sb: modal.Sandbox, state: Session) -> None:
    """Check the whole change in Git and the browser, then save what the publisher needs to the Volume."""
    base = state["head"]
    if not state["patch"]:
        raise RuntimeError("No changes against the starting commit. Try another instruction.")
    # Check the whole ticket. A follow-up must also fix errors from earlier turns.
    shell(sb, f"git diff --cached --check {base}")
    revision = Path("/reviews") / state["sid"]
    checks = run_browser_checks(sb, state["view"], revision, "after")
    state["checks"] = checks
    if not all(c["ok"] for c in checks.values()):
        raise RuntimeError("Browser checks failed. See checks in devai status.")
    # The publisher builds the PR commit from these files. It never sees the Sandbox.
    (revision / "changes.json").write_text(json.dumps(changed_files(sb, base)))
    reviews.commit()


# --- Review and session commands ---


@app.function()
def status(sid: str) -> dict[str, Any]:
    """Return the session record without the patch."""
    state = load(sid)
    state.pop("patch", None)
    return state


@app.function()
def review(sid: str) -> bytes:
    """Return the saved cumulative patch."""
    state = load(sid)
    if state["status"] not in {"ready", "completed"}:
        raise ValueError("No patch ready to review. Check devai status.")
    return state["patch"]


@app.function(max_containers=1)
def revise(sid: str, prompt: str) -> dict[str, str]:
    """Clear the previous turn's results, dispatch a follow-up and return the session ID and status."""
    state = load(sid)
    if state["status"] not in {"ready", "failed"}:
        raise ValueError("Session busy or completed")
    # Keep the ticket's checkpoint. Results and checks belong to one turn.
    for field in ("result", "checks", "error"):
        state.pop(field, None)
    state["status"] = "running"
    save(state)
    agent_turn.spawn(sid, prompt)
    return {"sid": sid, "status": "running"}


@app.function(timeout=2400)
def resume(sid: str) -> None:
    """Restart the session's Sandbox for preview if it has exited."""
    state = load(sid)
    if state["status"] == "running":
        raise ValueError("Wait for the agent before previewing")
    if not live_sandbox(state):
        sb = open_sandbox(state)
        save(state)
        wait_for_page(sb)


@app.function(timeout=300)
def sleep(sid: str) -> None:
    """Release the Sandbox. The checkpoint stays for the next preview or instruction."""
    state = load(sid)
    if state["status"] == "running":
        raise ValueError("Turn in progress")
    if sb := live_sandbox(state):
        sb.terminate(wait=True)


@app.function(timeout=300)
def stop(sid: str) -> None:
    """Close the session and delete its Sandbox, checkpoint and review files."""
    # Remove the record first. A running turn sees that and does not save its result.
    state: Session = db.pop("session:" + sid)
    if sb := live_sandbox(state):
        sb.terminate(wait=True)
    try:
        reviews.remove_file("/" + sid, recursive=True)
    except FileNotFoundError:
        pass  # No turn reached the browser checks.
    if state.get("checkpoint"):
        modal.Image.objects.delete(state["checkpoint"])


# --- Prepared environment ---


# Every new ticket calls this first. The daily schedule also renews the snapshot when nobody
# is working, and Cron keeps its time across deploys.
@app.function(
    timeout=2400, max_containers=1, volumes={"/reviews": reviews}, schedule=modal.Cron("0 8 * * *")
)
def build_base() -> dict[str, Any]:
    """Refresh the base Image and return its metadata or an 'unchanged' record with the current SHA."""
    runtime = modal.Image.from_name("devai-visx:node24").build(app)
    previous = reusable_base(db.get("base:visx"), runtime.object_id, now=time.time())
    base = snapshot_base(runtime, previous)
    if base is None:
        return {"unchanged": previous["head"]}
    base["baseline"] = capture_base_baseline(base)
    db["base:visx"] = base
    return base


def capture_base_baseline(base: PreparedBase) -> str:
    """Validate the prepared snapshot and commit its screenshots before publishing its ID."""
    # Exercise the exact snapshot that new sessions will use. This copy needs only localhost.
    print("Checking prepared visx snapshot", base["image"], "at", base["head"])
    preview = modal.Sandbox.create(
        "bash",
        "-ec",
        SERVER,
        workdir="/code",
        image=modal.Image.from_id(base["image"]),
        app=app,
        cpu=2,
        memory=8192,
        block_network=True,
        timeout=600,
        tags={"base": "visx"},
    )
    try:
        wait_for_page(preview)
        baseline = Path("/reviews/baselines") / base["runtime"] / base["head"]
        run_browser_checks(preview, "all", baseline, "before")
        # Make the PNGs visible to other Functions before advertising the new base.
        reviews.commit()
        return str(baseline)
    finally:
        preview.terminate()


# --- Review file transport ---


def run_browser_checks(sb: modal.Sandbox, view: str, directory: Path, phase: str) -> dict:
    """Run Playwright in the Sandbox and copy its PNGs out. Only the controller writes the Volume."""
    output = shell(sb, f"PYTHONPATH=/opt/runner:/opt/review python3 -m sandbox.visx_checks {view} {phase}")
    views = [view]
    if view == "all":
        views = VIEWS
    for name in views:
        folder = directory / name
        folder.mkdir(parents=True, exist_ok=True)
        for size in SIZES:
            (folder / f"{size}.png").write_bytes(sb.filesystem.read_bytes(f"/tmp/{name}-{size}.png"))
    if phase == "before":
        return {}
    return json.loads(output)


def screenshots(state: Session) -> dict[str, bytes]:
    """Pair the original checkout's screenshots with the latest turn's."""
    # A warm reader needs reload() to see another container's commit to the Volume.
    reviews.reload()
    images = {}
    for label, folder in [("before", Path(state["baseline"])), ("after", Path("/reviews") / state["sid"])]:
        for size in SIZES:
            images[f"{label}-{size}.png"] = (folder / state["view"] / f"{size}.png").read_bytes()
    return images


def changed_files(sb: modal.Sandbox, base: str) -> list[dict[str, Any]]:
    """Return GitHub tree entries for staged files added, changed or deleted since the base commit."""
    raw = shell(sb, f"git diff --cached --raw -z --no-abbrev --no-renames {base}")
    # Each raw diff entry is a pair: mode/SHA metadata, then the filename.
    entries = []
    parts = raw.split("\0")
    for change, path in zip(parts[::2], parts[1::2]):
        _, mode, _, blob, _ = change[1:].split()
        if mode == "000000":
            entries.append({"path": path, "type": "blob", "mode": "100644", "sha": None})
            continue
        # A formatter or the dev server may have edited the file since the checkpoint.
        # Read the staged Git blob, preserving trailing newlines and other whitespace.
        content = sb.exec("git", "cat-file", "blob", blob, workdir="/code", text=False).stdout.read()
        entries.append({"path": path, "type": "blob", "mode": mode, "content": content.decode()})
    return entries
