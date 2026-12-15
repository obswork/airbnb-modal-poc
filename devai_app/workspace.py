"""Sandbox lifecycle: prepare a checkout, start a workspace, or restore its checkpoint."""

import time
from dataclasses import dataclass

import modal

from .app import DevAIError, app
from .state import PreparedBase, WorkspaceInfo

# Rebuild before the default 30-day filesystem snapshot expiry.
MAX_BASE_REUSE_AGE = 29 * 24 * 60 * 60
# Renew an unchanged checkout's snapshot once per day.
BASE_SNAPSHOT_INTERVAL = 24 * 60 * 60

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


def reusable_base(
    previous: PreparedBase | None, runtime_id: str, *, cold: bool, now: float
) -> PreparedBase | None:
    """Reuse only a recent checkout built with the same runtime."""
    if not previous or cold or previous.get("runtime") != runtime_id:
        return None
    if now - previous["created"] > MAX_BASE_REUSE_AGE:
        return None
    return previous


def snapshot_base(runtime: modal.Image, previous: PreparedBase | None) -> PreparedBase | None:
    """Refresh upstream and snapshot it; None means the existing snapshot is still fresh."""
    image = modal.Image.from_id(previous["image"]) if previous else runtime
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
    """Wait for the port and first compilation before opening a browser."""
    sb.wait_until_ready(timeout=180)
    shell(
        sb,
        "curl --retry 5 --retry-delay 1 --retry-connrefused -fsSL --max-time 100 http://localhost:3000/ -o /dev/null",
        "Load the dev server homepage",
    )


@dataclass(frozen=True)
class Workspace:
    sandbox: modal.Sandbox
    head: str
    info: WorkspaceInfo


def open_workspace(
    sid: str,
    user: str,
    image_id: str,
    *,
    checkpoint: str | None = None,
    head: str | None = None,
    cold: bool = False,
) -> Workspace:
    """Start the server and return its sandbox, Git base and startup timing; no session writes."""
    if checkpoint and not head:
        raise ValueError("A restored workspace needs its original Git base")
    started = time.monotonic()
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
        image=modal.Image.from_id(checkpoint or image_id),
        name="session-" + sid,
        readiness_probe=modal.Probe.with_tcp(3000),
        outbound_policy=policy,
        cpu=2,
        memory=8192,
        idle_timeout=1500,
        timeout=86400,
        tags={"session": sid, "repo": "visx", "user": user},
    )
    try:
        # Only a new ticket pulls upstream. On restore we keep the original diff base
        # and start with INFERENCE so agent-written files never run with setup access.
        if not checkpoint:
            head = prepare(sb, clone=cold)
            shell(sb, f"git switch -c devai/{sid}", "Create ticket branch")
            # Replacing the policy cuts off GitHub and registry access for every process in the Sandbox.
            sb.set_outbound_policy(INFERENCE)

        setup = time.monotonic() - started
        # The server command uses exec to replace Bash as the entrypoint.
        sb.stdin.write(SERVER + "\n")
        sb.stdin.drain()
        return Workspace(sb, head, {"mode": mode, "setup_s": round(setup, 2)})
    except Exception:
        sb.terminate()
        raise
