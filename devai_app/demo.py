"""Run three visx tickets in parallel and open a private PR for each passing change."""

import argparse
import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from textwrap import wrap
from threading import Lock

from rich.console import Console
from rich.text import Text

console = Console()
CLI = Path(__file__).resolve().parent.parent / "devai"
REVIEW = Path("devai-review")
TICKETS = {
    "DEV-123": (
        "gallery",
        "packages/visx-demo/src/components/Gallery/index.tsx",
        """Show the filtered gallery count and a clear button
In {path}, when a package is selected,
show the filtered tile count as '8 results' (use the actual number, singular for 1)
and a visible native button labeled 'Clear filter' near the Filter heading above
the package links. Clear the query via the existing Next router. Keep the controls
compact on mobile. Preserve the grid and the existing filter links.""",
    ),
    "DEV-124": (
        "bars",
        "packages/visx-demo/src/sandboxes/visx-bars/Example.tsx",
        """Label the letters below the bars in the Bars example
In {path} render one SVG text label
per bar, F through Z in data order. Center the letter under the bar, on a common
baseline in the existing bottom margin. Use legible, high-contrast labels that fit
at 350px chart width without overlapping. Preserve the existing bars and events.""",
    ),
    "DEV-125": (
        "nav",
        "packages/visx-demo/src/components/NavItem.tsx",
        """Highlight the current page in the top navigation
In {path} use the Next pages router to show
the active internal link with a visible red underline and stronger weight. Match its
pathname exactly, ignoring query parameters. Leave external links and layout alone.""",
    ),
}
GUIDANCE = """Inspect the file first. Keep the patch focused on that file. Run git diff --check
and inspect the diff. The controller runs the browser checks. Skip installs and full builds.
End with a brief PR summary and what you checked. Do not commit or push."""


def cli(*args):
    """Use the same deployed commands as an individual ticket."""
    try:
        return subprocess.check_output([str(CLI), *args], text=True, stderr=subprocess.PIPE, timeout=2500)
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.strip().splitlines() or ["Command failed"]
        raise RuntimeError(f"devai {args[0]} · {message[-1]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"devai {args[0]} timed out") from exc


def submit(ticket, args):
    """Start a ticket and return its receipt while the agent continues remotely."""
    view, path, task = TICKETS[ticket]
    task = task.format(path=path)
    if ticket == "DEV-125":
        requirement = 'Mark only the active link with aria-current="page".'
        if args.iterate:
            requirement = "For this first pass only change visual styling. Leave ARIA for review."
        task += "\n" + requirement
    flags = []
    if args.auto or args.stage:
        flags.append("--stage")
    if args.no_publish:
        flags.append("--no-publish")
    start = time.monotonic()
    info = json.loads(cli("start", "--check", view, *flags, f"{ticket} {task}\n{GUIDANCE}"))
    return {"sid": info["sid"], "cli_s": round(time.monotonic() - start, 2)}


def wait_for_turn(ticket, sid, progress):
    """Report milestones as the controller records them."""
    seen = set()
    deadline = time.monotonic() + 600
    heartbeat = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = json.loads(cli("status", sid))
        if state.get("sandbox_id") and state.get("head") and "sandbox" not in seen:
            seen.add("sandbox")
            workspace = state["workspace"]
            timing = ""
            if "setup_s" in workspace:
                timing = f" · {workspace['setup_s']}s setup"
            progress(
                ticket,
                f"Workspace ready · visx {state['head'][:7]}",
                f"Sandbox {state['sandbox_id']} · {workspace['mode']}{timing}",
            )
        if state.get("agent_at") and "agent" not in seen:
            seen.add("agent")
            progress(
                ticket,
                "Claude is working on the ticket",
                "Claude Agent SDK · dev server on port 3000\nOutboundPolicy · Anthropic key injection (Beta)",
            )
        if state["status"] != "running":
            return state
        if time.monotonic() >= heartbeat:
            progress(ticket, "Still running · waiting for results")
            heartbeat = time.monotonic() + 20
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for results. Check devai status {sid}")


def wait_for_change(ticket, sid, progress):
    """Give the agent one chance to fix a failed turn before withholding publication."""
    state = wait_for_turn(ticket, sid, progress)
    if state["status"] in {"failed", "awaiting_review"}:
        view, path, task = TICKETS[ticket]
        problem = state.get("error") or state["status"]
        progress(ticket, f"{problem} · retrying once", "revise → agent_turn.spawn()", "yellow")
        details = [c["detail"] for c in state.get("checks", {}).values() if not c["ok"]]
        if view == "nav":
            details.append('Mark only the active internal link with aria-current="page".')
        cli("revise", sid, "\n".join([task.format(path=path), GUIDANCE, problem, *details]))
        state = wait_for_turn(ticket, sid, progress)
    if state["status"] != "awaiting_publish" or not state.get("passed"):
        raise RuntimeError(state.get("error") or state["status"])
    return state


def code_diff(patch):
    """GitHub and local Git can abbreviate the same blob IDs to different lengths."""
    return re.sub(r"^index [0-9a-f]+\.\.[0-9a-f]+ ", "index ", patch, flags=re.MULTILINE)


def publish(ticket, state, progress):
    """Check this ticket's files, publish its branch and compare the GitHub diff before opening a PR."""
    sid = state["sid"]
    path = TICKETS[ticket][1]
    checks = state["checks"]
    if not all(checks[size]["ok"] for size in ("desktop", "mobile")):
        raise RuntimeError("Incomplete browser checks")
    progress(
        ticket,
        "Playwright passed on desktop and mobile",
        f"{checks['desktop']['detail']}\nCheckpoint Image {state['checkpoint']}",
        "green",
    )
    folder = Path(cli("artifacts", sid).strip())
    for phase in ("before", "after"):
        for size in ("desktop", "mobile"):
            if not (folder / f"{phase}-{size}.png").is_file():
                raise RuntimeError("Missing screenshot. PR withheld.")
    patch = cli("diff", sid)
    # Each fixed ticket names a single source file. Reject edits outside that file.
    files = [line for line in patch.splitlines() if line.startswith("diff --git ")]
    if files != [f"diff --git a/{path} b/{path}"] or patch != (folder / "change.patch").read_text():
        raise RuntimeError("Unexpected patch. Inspect the staged changes before publishing.")
    progress(
        ticket,
        "Patch and screenshots ready · publishing the branch",
        f"Review Volume → {folder}\nBranch · {state['branch']}",
    )
    sha = cli("publish", sid).strip()
    # Reading the published diff records its SHA. The publisher checks it again at PR creation.
    if code_diff(cli("diff", sid)) != code_diff(patch):
        raise RuntimeError("GitHub diff differs from the saved patch. PR withheld.")
    progress(
        ticket,
        f"GitHub diff matches · opening PR at {sha[:8]}",
        "GitHub publisher · verify SHA and attach four screenshots",
    )
    url = cli("pr", sid).strip()
    progress(ticket, "PR opened · #" + url.rsplit("/", 1)[-1], url, "green")
    return url


def run(args):
    """Dispatch in parallel, save receipts as they arrive and publish each passing ticket independently."""
    started = time.monotonic()

    def progress(ticket, message, detail="", style="cyan"):
        # One print per update keeps concurrent tickets' output together.
        line = Text()
        line.append(f"  {time.monotonic() - started:4.0f}s   ", style="dim")
        line.append(ticket.ljust(10), style=f"bold {style}")
        line.append(message, style="default")
        if args.verbose:
            for row in detail.splitlines():
                for part in wrap(row, width=max(30, console.width - 20), break_on_hyphens=False):
                    line.append("\n" + " " * 20 + part, style="dim")
        console.print(line)

    if args.auto:
        console.print("\n[bold]01   Prepare once[/]   ·   airbnb/visx\n")
        progress(
            "Build", "Checking the prepared workspace", "build_base · pull, build and snapshot if needed"
        )
        base = json.loads(cli("build"))
        head = base.get("unchanged") or base["head"]
        progress("Ready", f"Prepared checkout · {head[:7]}", base.get("image", "Reusing the saved Image"))

    console.print("\n[bold]02   Run in parallel[/]\n")
    for ticket, (_, _, task) in TICKETS.items():
        console.print(f"  [bold]{ticket}[/]   {task.splitlines()[0]}")
    REVIEW.mkdir(exist_ok=True)
    batch = REVIEW / f"batch-{time.time_ns()}.json"
    records, results = {}, {}
    lock = Lock()
    publishing = False

    def run_ticket(ticket):
        nonlocal publishing
        record = submit(ticket, args)
        sid = record["sid"]
        # Save each session immediately so an interrupted run can be reviewed later.
        with lock:
            records[ticket] = record
            batch.write_text(json.dumps(records, indent=2))
            if len(records) == 1:
                console.print(f"\n  [dim]{batch}[/]\n")
        if not args.auto:
            print(ticket, sid, f"{record['cli_s']}s", flush=True)
            return

        progress(ticket, "Starting a workspace", f"start_session → Dict → agent_turn.spawn() · {sid}")
        state = wait_for_change(ticket, sid, progress)
        with lock:
            if not publishing:
                console.print("\n[bold]03   Check and publish[/]   ·   one private PR per passing ticket\n")
                publishing = True
        return publish(ticket, state, progress)

    with ThreadPoolExecutor(max_workers=len(TICKETS)) as pool:
        jobs = {pool.submit(run_ticket, ticket): ticket for ticket in TICKETS}
        for job in as_completed(jobs):
            ticket = jobs[job]
            try:
                results[ticket] = job.result()
            except (RuntimeError, OSError, ValueError, KeyError) as exc:
                progress(ticket, f"Stopped · {exc}", style="red")

    if not records:
        raise SystemExit("No tickets started. Check the errors above.")
    if not args.auto:
        return len(results) == len(TICKETS)

    console.print(
        f"\n[bold]{len(results)} of {len(TICKETS)} PRs opened[/]   ·   {time.monotonic() - started:.0f}s\n"
    )
    for ticket, url in sorted(results.items()):
        console.print(f"  [bold green]{ticket}[/]   {url}")
    if len(results) != len(TICKETS):
        console.print(f"\nInspect saved sessions with python -m devai_app.demo review --batch {batch}")
    return len(results) == len(TICKETS)


def review(ticket, record):
    """Inspect whatever has finished, without waiting for other agents or opening a PR."""
    sid = record["sid"]
    state = json.loads(cli("status", sid))
    lines = [f"{ticket}  {sid}  {state['status']}  CLI {record['cli_s']}s"]
    for key, label in [
        ("created_at", "Ticket submitted"),
        ("started_at", "Turn started"),
        ("agent_at", "Agent started"),
        ("http_at", "HTTP ready"),
        ("agent_done_at", "Agent finished"),
        ("ready_at", "Review ready"),
        ("published_at", "Branch updated"),
        ("failed_at", "Failed"),
    ]:
        if key in state:
            lines.append(f"{label} {datetime.fromtimestamp(state[key]):%H:%M:%S}")
    if state.get("cost_usd") is not None:
        lines.append(f"Estimated inference ${state['cost_usd']:.4f}")
    for size, check in state.get("checks", {}).items():
        outcome = "FAIL"
        if check["ok"]:
            outcome = "PASS"
        lines.append(f"{size} {outcome}  {check['detail']}")
    if state.get("error"):
        lines.append(state["error"])
    if state.get("pr"):
        lines.append(state["pr"])
    if state.get("evidence"):
        lines.append(cli("artifacts", sid).strip())
    if state["status"] in {"awaiting_review", "awaiting_publish", "completed"}:
        if state["status"] == "awaiting_publish":
            lines.append("Staged in the remote workspace. Publish, then review the GitHub diff.")
        lines.append(cli("diff", sid))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", choices=["start", "review"], help="Dispatch only or inspect a batch"
    )
    parser.add_argument("--verbose", action="store_true", help="Show the Modal components and IDs")
    parser.add_argument("--iterate", action="store_true", help="Manual mode with a visual-only first pass")
    parser.add_argument("--batch", type=Path, help="Review this saved batch instead of the latest")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--stage", action="store_true", help="Dispatch only and hold changes for devai publish"
    )
    mode.add_argument("--no-publish", action="store_true", help="Dispatch only with no GitHub writes")
    args = parser.parse_args()
    if args.batch and args.command != "review":
        parser.error("Use --batch with review")
    args.auto = not (args.command or args.stage or args.no_publish or args.iterate)
    if args.command != "review":
        if not run(args):
            raise SystemExit(1)
        return

    batch = args.batch or max(REVIEW.glob("batch-*.json"), default=None)
    if not batch:
        parser.error("Start a batch first")
    records = json.loads(batch.read_text())
    with ThreadPoolExecutor(max_workers=len(TICKETS)) as pool:
        jobs = [pool.submit(review, ticket, record) for ticket, record in records.items()]
        for job in as_completed(jobs):
            print(job.result(), flush=True)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
