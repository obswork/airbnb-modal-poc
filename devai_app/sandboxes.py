"""Everything done in a Sandbox: prepare the checkout, start or restore a ticket, run Claude and check the change."""

import json
from typing import Any

import modal

from .app import app, db, reviews
from .config import (
    AGENT_IMAGE_RETENTION,
    DEFAULT_TIMEOUT,
    SANDBOX_LIFETIME,
)
from .state import AgentImage, Session

SERVER = "exec yarn workspace @visx/demo dev -H 0.0.0.0 -p 3000"
UPSTREAM = "airbnb/visx"

# Build Sandboxes only: GitHub and the Yarn registry.
SETUP = modal.OutboundPolicy(
    routes=[
        modal.OutboundRoute.tls(domains=["github.com", "registry.yarnpkg.com"]),
        modal.OutboundRoute.any().block(),
    ],
)
# Agent Sandboxes: Anthropic only. Modal injects the key outside the Sandbox (Beta), so the
# agent never sees it, though any process inside can still call Anthropic.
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


def snapshot_agent_image(builder_image: modal.Image) -> AgentImage:
    """Clone and build visx on the builder Image, and snapshot the result as a new Agent Image."""
    sb = modal.Sandbox.create(
        app=app,
        image=builder_image,
        cpu=2,
        memory=8192,
        timeout=DEFAULT_TIMEOUT,
        outbound_policy=SETUP,
        tags={"build": "visx"},
    )
    try:
        shell(sb, f"git clone --depth 1 https://github.com/{UPSTREAM}.git .")
        shell(sb, "(yarn install --immutable && yarn build && yarn docs:generate) > /tmp/setup.log 2>&1")
        head = shell(sb, "git rev-parse HEAD")
        image = sb.snapshot_filesystem(ttl=AGENT_IMAGE_RETENTION)
        return {"image": image.object_id, "head": head, "builder_image": builder_image.object_id}
    finally:
        sb.terminate()


def open_sandbox(state: Session) -> modal.Sandbox:
    """Return the session's live Sandbox, restore it from the Volume, or start a new ticket."""
    if "sandbox_id" in state:
        sb = modal.Sandbox.from_id(state["sandbox_id"])
        # poll() is None while the Sandbox is running.
        if sb.poll() is None:
            return sb
        sb = start_sandbox(state["sid"], state["user"], state["agent_image"])
        # Git's index is stale in a fresh container, and apply --index refuses until refreshed.
        shell(
            sb,
            "git update-index -q --refresh && git apply --index /reviews/change.patch"
            " && mkdir -p ~/.claude && cp -r /reviews/claude ~/.claude/projects",
        )
    else:
        agent_image: AgentImage = db["agent_image"]
        state.update(head=agent_image["head"], agent_image=agent_image["image"])
        sb = start_sandbox(state["sid"], state["user"], agent_image["image"])
    state["sandbox_id"] = sb.object_id
    return sb


def start_sandbox(sid: str, user: str, image_id: str) -> modal.Sandbox:
    """Start a ticket's Sandbox on the prepared checkout, with the dev server as its entry point."""
    return modal.Sandbox.create(
        "bash",
        "-ec",
        SERVER,
        workdir="/code",
        app=app,
        image=modal.Image.from_id(image_id),
        name="session-" + sid,
        outbound_policy=INFERENCE,
        volumes={"/reviews": reviews.with_mount_options(sub_path="/" + sid)},
        cpu=2,
        memory=8192,
        idle_timeout=DEFAULT_TIMEOUT,
        timeout=SANDBOX_LIFETIME,
        tags={"session": sid, "repo": "visx", "user": user},
    )


def run_agent(sb: modal.Sandbox, state: Session, prompt: str) -> None:
    """Run Claude in the Sandbox, resuming the ticket's conversation, and save its result."""
    process = sb.exec(
        "python3",
        "-m",
        "sandbox.agent",
        prompt,
        state.get("agent_session_id", ""),
        env={"PYTHONPATH": "/opt/runner:/opt/agent"},
        timeout=DEFAULT_TIMEOUT,
    )
    # Warm the dev server while Claude works. --retry-connrefused alone gives up at once.
    shell(
        sb,
        "curl --retry 60 --retry-delay 1 --retry-all-errors -fsSL --max-time 100 http://127.0.0.1:3000/ -o /dev/null",
    )
    output = process.stdout.read()
    code = process.wait()
    if code != 0:
        raise RuntimeError(f"Claude runner exited with status {code}")
    result = json.loads(output)
    state["result"] = result
    state.setdefault("agent_session_id", result["agent_session_id"])
    print(state["sid"], state["user"], result["model_usage"], result["cost_usd"])
    if not result["ok"]:
        raise RuntimeError("Claude stopped before completing the instruction")


def collect_review(sb: modal.Sandbox, state: Session) -> list[dict[str, Any]]:
    """Check the whole change in Git and the browser. Return the files to push."""
    base = state["head"]
    # Stage, don't commit: the only commit is the one pushed to GitHub.
    shell(sb, f"git add -A && git diff --cached --check {base}")
    entries = changed_files(sb, base)
    if not entries:
        raise RuntimeError("No changes against the starting commit. Try another instruction.")
    command = f"PYTHONPATH=/opt/runner:/opt/review python3 -m sandbox.visx_checks {state['view']}"
    state["checks"] = json.loads(shell(sb, command))
    if not all(c["ok"] for c in state["checks"].values()):
        raise RuntimeError("Browser checks failed. See checks in devai status.")
    return entries


def save_turn(sb: modal.Sandbox, base: str) -> None:
    """Save a ready turn to the session's Volume folder, so a later follow-up can restore it."""
    shell(
        sb,
        f"git diff --cached --binary {base} > /reviews/change.patch && rm -rf /reviews/claude"
        " && cp -r ~/.claude/projects /reviews/claude && sync /reviews",
    )


def changed_files(sb: modal.Sandbox, base: str) -> list[dict[str, Any]]:
    """Return GitHub tree entries for staged files added, changed or deleted since the base commit."""
    raw = shell(sb, f"git diff --cached --raw -z --no-abbrev --no-renames {base}")
    # Each raw diff entry is a pair: metadata, then the filename.
    entries = []
    parts = raw.split("\0")
    for change, path in zip(parts[::2], parts[1::2]):
        _, mode, _, blob, _ = change[1:].split()
        if mode == "000000":
            entries.append({"path": path, "type": "blob", "mode": "100644", "sha": None})
            continue
        # Read the staged blob, not the working file, which may have changed since.
        content = sb.exec("git", "cat-file", "blob", blob, workdir="/code", text=False).stdout.read()
        entries.append({"path": path, "type": "blob", "mode": mode, "content": content.decode()})
    return entries


def shell(sb: modal.Sandbox, command: str) -> str:
    """Run Bash in the Sandbox's /code directory and return stripped stdout."""
    process = sb.exec("bash", "-ec", command, timeout=DEFAULT_TIMEOUT, workdir="/code")
    output = process.stdout.read()
    if code := process.wait():
        raise RuntimeError(f"Sandbox command failed (exit {code}): {command[:80]}")
    return output.strip()
