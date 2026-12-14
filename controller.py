"""Prepare a reusable visx checkout."""

import time
from typing import Any

import modal

from app import DevAIError, app, db

# --- Configuration ---

# Our SETUP OutboundPolicy ONLY allows access to the domains we require for building the sandbox image.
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
        # Retry a transient GitHub failure before giving up on the refresh.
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


# --- Environment preparation ---
# max_containers=1 runs builds one at a time so they don't race to update the same base Image ID.
@app.function(timeout=2400, max_containers=1)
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

    db["base:visx"] = base
    return base
