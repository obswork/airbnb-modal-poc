"""Prepare visx, run coding sessions and optionally publish to a private copy."""

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import modal

from app import DevAIError, app, db, reviews, screenshots
from github import GITHUB, GitHub

# --- Configuration ---

VIEWS = ("home", "gallery", "bars", "nav")
SERVER = "exec yarn workspace @visx/demo dev -H 0.0.0.0 -p 3000"

# Our SETUP OutboundPolicy ONLY allows access to the domains we require for building the sandbox image.
# We must opt into TLS decryption when we create the Sandbox. The setup routes only
# check hostnames, but switching to INFERENCE later requires access to the HTTP headers.
SETUP = modal.OutboundPolicy(
    allow_tls_decryption=True,
    routes=[
        modal.OutboundRoute.tls(
            domains=[
                "github.com",
                "registry.npmjs.org",
                "registry.yarnpkg.com",
                "repo.yarnpkg.com",
            ]
        ),
        modal.OutboundRoute.any().block(),
    ],
)
# Our INFERENCE OutboundPolicy ONLY allows access to the defined LLM provider and uses secret injection (beta)
# to securely provide the required API key. The (untrusted) coding agent never sees this key.
# Any process in this Sandbox can still make authenticated calls to that provider.
INFERENCE = modal.OutboundPolicy(
    allow_tls_decryption=True,
    routes=[
        modal.OutboundRoute.https(
            domains=["api.anthropic.com"],
            header_replacements=[
                {
                    "secret": modal.Secret.from_name(
                        "airbnb-devai-anthropic", required_keys=["ANTHROPIC_API_KEY"]
                    ),
                    "headers": {"x-api-key": "$ANTHROPIC_API_KEY"},
                }
            ],
        ),
        modal.OutboundRoute.any().block(),
    ],
)


# --- Sandbox utilities ---
def shell(sb: modal.Sandbox, command: str, step: str = "Sandbox command") -> str:
    """Run Bash in the Sandbox's /code directory and return stripped stdout.

    On failure report the step and exit status. Repository scripts control stdout and stderr.
    """
    # Each exec starts a new process, so a previous cd won't carry over.
    process = sb.exec("bash", "-ec", command, timeout=1800, workdir="/code")
    output = process.stdout.read()
    code = process.wait()
    if code != 0:
        raise DevAIError(f"{step} failed (exit {code})")
    return output.strip()


def prepare(sb: modal.Sandbox, clone: bool) -> str:
    """Clone or update visx and return its HEAD commit SHA.

    Install project dependencies and build only on a fresh clone or when HEAD changes.
    """
    checkout = "git clone --depth 1 https://github.com/airbnb/visx.git ."
    step = "Clone upstream"
    before = None
    if not clone:
        before = shell(sb, "git rev-parse HEAD", "Read prepared commit")
        step = "Refresh upstream after retry"
        # A transient GitHub failure should not cost the developer a whole new session.
        checkout = "git pull --ff-only origin master || (sleep 1 && git pull --ff-only origin master)"
    shell(sb, checkout, step)
    if before is not None and before == shell(sb, "git rev-parse HEAD"):
        return before
    shell(
        sb,
        "(yarn install --immutable && yarn build && yarn docs:generate) > /tmp/setup.log 2>&1",
        "Install dependencies and build visx",
    )
    return shell(sb, "git rev-parse HEAD")


# --- Review files ---
def capture(sb: modal.Sandbox, view: str, directory: Path, phase: str) -> dict:
    """Save the two expected PNGs per view. Only the controller can write the shared Volume."""
    output = shell(sb, f"python3 /opt/review/capture.py {view} {phase}", f"Capture {phase} {view}")
    views = [view]
    if view == "all":
        views = VIEWS
    for name in views:
        folder = directory / name
        folder.mkdir(parents=True, exist_ok=True)
        for size in ("desktop", "mobile"):
            png = sb.filesystem.read_bytes(f"/tmp/{name}-{size}.png")
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid screenshot")
            (folder / f"{size}.png").write_bytes(png)
    if phase == "before":
        return {}
    return json.loads(output)


@app.function(volumes={"/reviews": reviews.with_mount_options(read_only=True)})
def artifacts(sid: str) -> dict[str, bytes]:
    """Download the latest review bundle without waking the Sandbox."""
    state = db["session:" + sid]
    if not state.get("evidence"):
        raise ValueError("No screenshots for this turn")
    files = screenshots(state)
    folder = Path("/reviews") / sid / state["commit"]
    for name in ("checks.json", "change.patch"):
        files[name] = (folder / name).read_bytes()
    return files


# --- Environment preparation ---
# max_containers=1 runs builds one at a time so they don't race to update the same base Image ID.
@app.function(timeout=2400, max_containers=1, volumes={"/reviews": reviews})
def build_base(*, cold: bool = False) -> dict[str, Any]:
    """Refresh the base Image and return its metadata or an 'unchanged' record with the current SHA."""
    # For a named Image, build() resolves the published ID. A changed ID means the
    # previous checkout could contain an older agent.py or SDK.
    runtime = modal.Image.from_name("devai-visx:node24").build(app)
    runtime_id = runtime.object_id
    previous = db.get("base:visx") or {}
    if cold or previous.get("runtime") != runtime_id or time.time() - previous["created"] > 29 * 86400:
        previous = {}

    image = runtime
    if previous:
        image = modal.Image.from_id(previous["image"])
    # Sandbox.create() starts an isolated environment with the Image's filesystem.
    sb = modal.Sandbox.create(
        app=app,
        image=image,
        cpu=2,
        memory=8192,
        timeout=2100,
        outbound_policy=SETUP,
        tags={"base": "visx"},
    )
    try:
        head = prepare(sb, clone=not previous)
        if previous and head == previous["head"] and time.time() - previous["created"] < 86400:
            return {"unchanged": head}
        # .snapshot_filesystem() saves the built repo and its dependencies as a reusable Image.
        # New sessions keep using the previous Image until we publish the new ID.
        image = sb.snapshot_filesystem()
        base = {"image": image.object_id, "head": head, "created": time.time(), "runtime": runtime_id}
    finally:
        sb.terminate()

    # Exercise the exact snapshot that new sessions will use. This copy needs only localhost.
    print("Checking prepared visx snapshot", base["image"], "at", head)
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
        # A network-blocked Sandbox cannot use a TCP readiness probe. Check from inside it.
        shell(
            preview,
            "curl --retry 30 --retry-delay 1 --retry-connrefused -fsSL --max-time 100 http://localhost:3000/ -o /dev/null",
        )
        baseline = Path("/reviews/baselines") / runtime_id / head
        capture(preview, "all", baseline, "before")
        # Make the PNGs visible to other Functions before advertising the new base.
        reviews.commit()
        base["baseline"] = str(baseline)
    finally:
        preview.terminate()

    db["base:visx"] = base
    return base


@app.function(schedule=modal.Period(minutes=30))
def refresh() -> None:
    """Refresh visx only if someone started a session in the past 24 hours."""
    if db.get("refresh:visx", 0) > time.time():
        # .spawn() starts a Function in the background without waiting for it to finish.
        build_base.spawn()


# --- Workspace management ---
def prepared_base() -> dict:
    """Look up the prepared visx checkout and the runtime it was built from."""
    base = db.get("base:visx")
    if not base or not base.get("runtime"):
        raise ValueError("Run devai build first")
    return base


def wait_for_page(sb: modal.Sandbox) -> None:
    """Wait for the port and first compilation before opening a browser."""
    sb.wait_until_ready(timeout=180)
    shell(
        sb,
        "curl --retry 5 --retry-delay 1 --retry-connrefused -fsSL --max-time 100 http://localhost:3000/ -o /dev/null",
        "Load the dev server homepage",
    )


def open_workspace(state: dict[str, Any], cold: bool = False) -> modal.Sandbox:
    """Start or restore the checkout and launch the server without waiting for compilation."""
    started = time.monotonic()
    sid = state["sid"]
    checkpoint = state.get("checkpoint")
    mode, policy = "base", SETUP
    if checkpoint:
        mode, policy = "restore", INFERENCE
    if cold:
        mode = "cold"

    # Bash waits on stdin so we can finish setup before starting the dev server.
    sb = modal.Sandbox.create(
        "bash",
        "-se",
        workdir="/code",
        app=app,
        image=modal.Image.from_id(checkpoint or state["base_image"]),
        name="session-" + sid,
        readiness_probe=modal.Probe.with_tcp(3000),
        outbound_policy=policy,
        cpu=2,
        memory=8192,
        idle_timeout=1500,
        timeout=86400,
        tags={"session": sid, "repo": "visx", "user": state["user"]},
    )
    try:
        # Only a new ticket pulls upstream. On restore we keep the original diff base
        # and start with INFERENCE so agent-written files never run with setup access.
        if not checkpoint:
            state["head"] = prepare(sb, clone=cold)
            shell(sb, f"git switch -c devai/{sid}", "Create ticket branch")
            # Replacing the policy cuts off GitHub and registry access for every process in the Sandbox.
            sb.set_outbound_policy(INFERENCE)

        state["sandbox_id"] = sb.object_id
        setup = time.monotonic() - started
        # The server command uses exec to replace Bash as the entrypoint.
        sb.stdin.write(SERVER + "\n")
        sb.stdin.drain()
        state["workspace"] = {"mode": mode, "setup_s": round(setup, 2)}
        return sb
    except Exception:
        sb.terminate()
        raise


@app.function(timeout=2400)
def benchmark_start(cold: bool) -> dict:
    """Time one workspace through its first HTTP response, then release it."""
    base = prepared_base()
    # Both paths use the same runtime. Only the cold path needs to clone and build visx.
    state = {"sid": uuid.uuid4().hex[:16], "user": "benchmark", "base_image": base["image"]}
    if cold:
        state["base_image"] = base["runtime"]

    started = time.monotonic()
    sb = open_workspace(state, cold=cold)
    try:
        wait_for_page(sb)
        return {
            "sid": state["sid"],
            "head": state["head"],
            **state["workspace"],
            "http_s": round(time.monotonic() - started, 2),
        }
    finally:
        sb.terminate(wait=True)


# --- Export Sandbox changes for the publisher ---
def changed_files(sb: modal.Sandbox, base: str, commit: str) -> list[dict[str, Any]]:
    """Return GitHub tree entries for files added, changed or deleted since the base commit."""
    raw = shell(sb, f"git diff --raw -z --no-abbrev --no-renames {base} {commit}")
    # Each raw diff entry is a pair: mode/SHA metadata, then the filename.
    entries = []
    parts = raw.split("\0")
    for change, path in zip(parts[::2], parts[1::2]):
        before, after, _, blob, _ = change[1:].split()
        if {before, after} - {"000000", "100644"}:
            raise DevAIError("Publishing requires regular, non-executable text files. Use devai pull.")
        entry = {"path": path, "type": "blob", "mode": "100644"}
        if after == "000000":
            entries.append({**entry, "sha": None})
            continue
        # A formatter or the dev server may have edited the file since the checkpoint.
        # Read the exact Git blob, preserving trailing newlines and other whitespace.
        process = sb.exec("git", "cat-file", "blob", blob, workdir="/code", text=False)
        content = process.stdout.read()
        if process.wait() != 0:
            raise DevAIError("Read committed Git blob failed")
        entries.append({**entry, "content": content.decode("utf-8")})
    return entries


# --- Agent execution ---
def failure(step: str, exc: Exception) -> str:
    """Keep the failing step visible without forwarding untrusted exception text."""
    if isinstance(exc, DevAIError):
        return f"{step}: {exc}"
    return f"{step} failed ({type(exc).__name__})"


def run_agent(sb: modal.Sandbox, state: dict, prompt: str) -> list[str]:
    """Collect the SDK result even when the page fails. Keep partial edits for review."""
    prior = state.get("agent_session_id", "")
    errors = []
    process = sb.exec("python3", "/opt/agent/agent.py", prompt, prior, timeout=600)
    # Compile the first page while Claude works. A broken page may be the very thing
    # the developer needs Claude to fix on the next turn.
    try:
        wait_for_page(sb)
        state["http_at"] = time.time()
    except Exception as exc:  # noqa: BLE001 - still collect the SDK result and edits
        errors.append(failure("Preview", exc))

    output = process.stdout.read()
    code = process.wait()
    state["agent_done_at"] = time.time()
    if code != 0:
        return errors + [f"Claude runner exited with status {code}"]
    try:
        result = json.loads(output)
    except json.JSONDecodeError:
        return errors + ["Claude runner returned an invalid result"]

    state["result"] = result
    # The SDK reports cumulative spend. Keep the last estimate even if a later turn fails to start.
    if result["cost_usd"] is not None:
        state["cost_usd"] = result["cost_usd"]
    print(state["sid"], state["user"], result["model_usage"], result["cost_usd"])
    if prior and result["agent_session_id"] != prior:
        errors.append("Claude did not resume the requested conversation")
    if not result["ok"]:
        errors.append("Claude stopped before completing the instruction. Inspect the partial changes.")
    return errors


def checkpoint(sb: modal.Sandbox, state: dict) -> None:
    """Save the cumulative patch and Claude transcript before any checks can fail."""
    base = state["head"]
    commit = shell(
        sb,
        f"""git add -A
git -c user.name=DevAI -c user.email=devai@example.invalid commit --allow-empty -qm 'feat: update session'
git diff --binary {base} HEAD > /tmp/result.patch
git rev-parse HEAD""",
        "Commit edits and export patch",
    )
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DevAIError("Invalid Sandbox commit")
    patch = sb.filesystem.read_bytes("/tmp/result.patch")
    # Only advance the saved revision once its filesystem and transcript can be restored together.
    image = sb.snapshot_filesystem()
    state.update(commit=commit, patch=patch, checkpoint=image.object_id)
    if state.get("result"):
        state.setdefault("agent_session_id", state["result"]["agent_session_id"])


@app.function(timeout=2400, volumes={"/reviews": reviews})
def agent_turn(sid: str, prompt: str) -> None:
    """Run one instruction in the background, checkpoint the edits and publish if configured."""
    key = "session:" + sid
    state = db.get(key)
    if not state:
        return  # Stopped while the worker was starting.
    sb = None
    step = "Open workspace"
    errors = []
    previous_patch = state.get("patch", b"")
    state.update(passed=False, evidence=False)
    try:
        if state.get("sandbox_id"):
            sb = modal.Sandbox.from_id(state["sandbox_id"])
            state["workspace"] = {"mode": "live"}
        # A Sandbox ID can outlast its process. poll() returns None while it is alive.
        if sb is None or sb.poll() is not None:
            sb = open_workspace(state)
        if key not in db:
            sb.terminate()
            return
        db[key] = state  # stop can now terminate the Sandbox during baseline capture.

        folder = Path("/reviews") / sid
        view = state["view"]
        if not state.get("baseline"):
            step = "Capture baseline"
            # An upstream change invalidates the shared before images.
            if state["head"] == state["prepared_head"]:
                state["baseline"] = state.get("prepared_baseline")
            if not state.get("baseline"):
                wait_for_page(sb)
                capture(sb, view, folder / "before", "before")
                reviews.commit()
                state["baseline"] = str(folder / "before")

        if key not in db:
            return
        step = "Run Claude"
        state["agent_at"] = time.time()
        db[key] = state
        errors = run_agent(sb, state, prompt)
        step = "Save changes"
        checkpoint(sb, state)

        step = "Check changes"
        base, commit = state["head"], state["commit"]
        # Check the whole ticket. A follow-up must also fix errors from earlier commits.
        check = sb.exec("git", "diff", "--check", base, commit, workdir="/code")
        if check.wait() != 0:
            errors.append("git diff --check failed. Check for whitespace errors or conflict markers.")

        step = "Capture browser evidence"
        revision = folder / commit
        checks = capture(sb, view, revision, "after")
        if not isinstance(checks, dict) or set(checks) != {"desktop", "mobile"}:
            raise DevAIError("Expected both desktop and mobile browser checks")
        state["checks"] = checks
        if not all(c["ok"] is True for c in checks.values()):
            errors.append("Browser checks failed. See checks in devai status.")
        (revision / "change.patch").write_bytes(state["patch"])
        (revision / "checks.json").write_text(json.dumps(checks, indent=2))
        if state["fork"] and not errors:
            step = "Prepare GitHub files"
            entries = changed_files(sb, base, commit)
            (revision / "changes.json").write_text(json.dumps(entries))
        step = "Save evidence"
        reviews.commit()
        state["evidence"] = True
    except Exception as exc:  # noqa: BLE001 - asynchronous callers see the failed step in status
        errors.append(failure(step, exc))

    if key not in db:
        return

    # A successful revert still needs to update an existing branch.
    patch = state.get("patch", b"")
    if not patch and not state.get("published") and not errors:
        errors.append("No changes against the starting commit. Try another instruction.")
    state["passed"] = not errors
    if errors:
        state["error"] = " ".join(errors)
        # Only offer a failed turn for review if it saved new edits.
        if not patch or patch == previous_patch:
            state.update(status="failed", failed_at=time.time(), evidence=False)
            db[key] = state
            return

    state.update(status="awaiting_review", ready_at=time.time())
    if state["fork"] and state["passed"]:
        state["status"] = "awaiting_publish"
    db[key] = state
    if state["status"] == "awaiting_publish" and not state["stage"]:
        try:
            GitHub().publish.remote(sid)
        except Exception as exc:  # noqa: BLE001 - keep unpublished changes retryable
            # A response can be lost after GitHub and the publisher have both finished.
            current = db.get(key)
            if current and current["status"] == "awaiting_publish" and current["commit"] == state["commit"]:
                current["error"] = failure("Publish", exc)
                db[key] = current


# --- Session management ---
@app.function(env=GITHUB)
def start_session(
    *,
    prompt: str,
    user: str = "unknown",
    publish: bool = True,
    view: str = "home",
    stage: bool = False,
) -> dict[str, str]:
    """Save the ticket and dispatch its first turn in the background."""
    if not prompt.strip():
        raise ValueError("Provide a task")
    if view not in VIEWS:
        raise ValueError("Choose a supported visx browser check")
    base = prepared_base()

    # The developer keeps this ID across restarts. Each replacement Sandbox gets its own ID.
    sid = uuid.uuid4().hex[:16]
    now = time.time()
    state = {
        "sid": sid,
        "user": user,
        "branch": f"devai/{sid}",
        "fork": None,
        "base_image": base["image"],
        "prepared_head": base["head"],
        "prepared_baseline": base.get("baseline"),
        "created_at": now,
        "started_at": now,
        "view": view,
        "status": "running",
    }
    if publish and GITHUB["DEVAI_GITHUB_REPO"]:
        state.update(
            fork=GITHUB["DEVAI_GITHUB_REPO"],
            github_user=GITHUB["DEVAI_GITHUB_USER"],
            stage=stage,
            title=prompt.strip().splitlines()[0][:90],
        )
    if stage and not state["fork"]:
        raise ValueError("Configure a private visx target to stage changes")
    db["refresh:visx"] = now + 86400
    db["session:" + sid] = state
    agent_turn.spawn(sid, prompt)
    return {"sid": sid, "status": "running"}


@app.function()
def status(sid: str) -> dict[str, Any]:
    """Return the session record without the patch."""
    state = db["session:" + sid]
    state.pop("patch", None)
    receipt = db.get("reviewed:" + sid)
    if receipt and receipt == (state["started_at"], state.get("published")):
        state["reviewed"] = state["published"]
    return state


@app.function()
def review(sid: str) -> bytes:
    """Return the cumulative diff and mark the published commit as reviewed on GitHub."""
    state = db["session:" + sid]
    if state["status"] not in {"awaiting_review", "awaiting_publish", "completed"}:
        raise ValueError("No patch ready to review. Check devai status.")
    if state["status"] == "awaiting_review" and state.get("published") and state["passed"]:
        return GitHub().diff.remote(sid)
    return state["patch"]


# Serialize the busy check and dispatch. The agent turns themselves can still run in parallel.
@app.function(max_containers=1)
def revise(sid: str, prompt: str) -> dict[str, str]:
    """Clear the previous review, dispatch a follow-up and return the session ID and status."""
    state = db["session:" + sid]
    editable = {"awaiting_review", "failed"}
    if state.get("stage") or state.get("error"):
        editable.add("awaiting_publish")
    if not prompt.strip():
        raise ValueError("Describe what to change")
    if state.get("pr") or state["status"] not in editable:
        raise ValueError("Session busy or completed")
    # Keep the ticket's checkpoint and cumulative cost. Results and checks belong to one turn.
    for field in (
        "result",
        "agent_at",
        "agent_done_at",
        "http_at",
        "ready_at",
        "failed_at",
        "checks",
        "passed",
        "published_at",
        "reviewed",
    ):
        state.pop(field, None)
    state.update(status="running", evidence=False, error=None, started_at=time.time())
    db["session:" + sid] = state
    agent_turn.spawn(sid, prompt)
    return {"sid": sid, "status": "running"}


@app.function(timeout=2400)
def resume(sid: str) -> None:
    """Restore the workspace for preview if the session's Sandbox has exited."""
    state = db["session:" + sid]
    if state["status"] == "running":
        raise ValueError("Wait for the agent before previewing")
    if not state.get("sandbox_id"):
        raise ValueError("No workspace yet. Check devai status and retry with devai revise.")
    if modal.Sandbox.from_id(state["sandbox_id"]).poll() is not None:
        sb = open_workspace(state)
        db["session:" + sid] = state
        wait_for_page(sb)


@app.function(timeout=300)
def end_session(
    sid: str, action: str = "stop", revision: str | None = None
) -> tuple[str, str, bytes] | None:
    """Pause or close a session, or return (base SHA, revision, patch) for a local pull."""
    state = db["session:" + sid]
    # Splitting export and finish keeps the session available if git apply fails locally.
    if action == "export":
        if state["status"] not in {"awaiting_review", "awaiting_publish"} or not state["patch"]:
            raise ValueError("No patch ready to apply. Check devai status.")
        return state["head"], state["commit"], state["patch"]
    if action not in {"stop", "sleep", "finish"}:
        raise ValueError("Unknown session action")
    if action != "stop" and state["status"] == "running":
        raise ValueError("Turn in progress")
    if action == "finish" and revision != state["commit"]:
        raise ValueError("Newer turn exists. Keeping session.")
    if action != "sleep":
        # Signal cancellation before terminating a Sandbox that may still be busy.
        db.pop("session:" + sid)
        db.pop("reviewed:" + sid, None)
    if state.get("sandbox_id"):
        sb = modal.Sandbox.from_id(state["sandbox_id"])
        if sb.poll() is None:
            sb.terminate(wait=True)
    # Sleep releases compute but keeps the session and checkpoint for the next preview or instruction.
    if action != "sleep":
        if state.get("commit") or state.get("baseline") == f"/reviews/{sid}/before":
            try:
                reviews.remove_file("/" + sid, recursive=True)
            except FileNotFoundError:
                pass  # Capture failed before writing its first image.
        if state.get("checkpoint"):
            modal.Image.objects.delete(state["checkpoint"])
