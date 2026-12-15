"""Sandbox lifecycle: prepare a checkout in a setup Sandbox, then start ticket Sandboxes from it."""

import time

import modal

from .app import app
from .state import PreparedBase

# Rebuild before the default 30-day filesystem snapshot expiry.
MAX_BASE_REUSE_AGE = 29 * 24 * 60 * 60
# Renew an unchanged checkout's snapshot once per day.
BASE_SNAPSHOT_INTERVAL = 24 * 60 * 60

SERVER = "exec yarn workspace @visx/demo dev -H 0.0.0.0 -p 3000"

# Our SETUP OutboundPolicy ONLY allows access to the domains we require for building the sandbox image.
# Only build Sandboxes get it. Its routes check hostnames, so it needs no TLS decryption.
SETUP = modal.OutboundPolicy(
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
# Every ticket Sandbox starts with this policy, so it never has GitHub or registry access.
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
def shell(sb: modal.Sandbox, command: str) -> str:
    """Run Bash in the Sandbox's /code directory and return stripped stdout."""
    # Each exec starts a new process, so a previous cd won't carry over.
    process = sb.exec("bash", "-ec", command, timeout=1800, workdir="/code")
    output = process.stdout.read()
    if code := process.wait():
        raise RuntimeError(f"Sandbox command failed (exit {code}): {command[:80]}")
    return output.strip()


def prepare(sb: modal.Sandbox, clone: bool) -> str:
    """Clone or pull visx and return its HEAD commit. Install and build only if the commit moved."""
    before = None if clone else shell(sb, "git rev-parse HEAD")
    if clone:
        shell(sb, "git clone --depth 1 https://github.com/airbnb/visx.git .")
    else:
        shell(sb, "git pull --ff-only origin master")
    head = shell(sb, "git rev-parse HEAD")
    if head != before:
        shell(sb, "(yarn install --immutable && yarn build && yarn docs:generate) > /tmp/setup.log 2>&1")
    return head


def reusable_base(previous: PreparedBase | None, runtime_id: str, *, now: float) -> PreparedBase | None:
    """Reuse only a recent checkout built with the same runtime."""
    if not previous or previous.get("runtime") != runtime_id:
        return None
    if now - previous["created"] > MAX_BASE_REUSE_AGE:
        return None
    return previous


def snapshot_base(runtime: modal.Image, previous: PreparedBase | None) -> PreparedBase | None:
    """Refresh upstream and snapshot it; None means the existing snapshot is still fresh."""
    # Only this Sandbox can reach GitHub and the package registries.
    sb = modal.Sandbox.create(
        app=app,
        image=modal.Image.from_id(previous["image"]) if previous else runtime,
        cpu=2,
        memory=8192,
        timeout=2100,
        outbound_policy=SETUP,
        tags={"base": "visx"},
    )
    try:
        head = prepare(sb, clone=not previous)
        if (
            previous
            and head == previous["head"]
            and time.time() - previous["created"] < BASE_SNAPSHOT_INTERVAL
        ):
            return None
        image = sb.snapshot_filesystem()
        return {
            "image": image.object_id,
            "head": head,
            "created": time.time(),
            "runtime": runtime.object_id,
        }
    finally:
        sb.terminate()


def wait_for_page(sb: modal.Sandbox) -> None:
    """Request the homepage from inside the Sandbox until the dev server has compiled it."""
    # --retry-connrefused alone gives up at once in a ticket Sandbox while the port is still closed.
    shell(
        sb,
        "curl --retry 60 --retry-delay 1 --retry-all-errors -fsSL --max-time 100 http://127.0.0.1:3000/ -o /dev/null",
    )


def start_sandbox(sid: str, user: str, image_id: str) -> modal.Sandbox:
    """Start the dev server on a prepared checkout or a session checkpoint; no session writes."""
    return modal.Sandbox.create(
        "bash",
        "-ec",
        SERVER,
        workdir="/code",
        app=app,
        image=modal.Image.from_id(image_id),
        name="session-" + sid,
        outbound_policy=INFERENCE,
        cpu=2,
        memory=8192,
        idle_timeout=600,
        timeout=86400,
        tags={"session": sid, "repo": "visx", "user": user},
    )
