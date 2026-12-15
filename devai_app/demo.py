"""Run three visx tickets in parallel and open a private PR for each ready change."""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from textwrap import wrap

from rich.console import Console
from rich.text import Text

from .cli import github, remote

console = Console()
# Each ticket names its browser check and its task. The first line becomes the PR title.
TICKETS = {
    "DEV-123": (
        "gallery",
        """Show the filtered gallery count and a clear button
In packages/visx-demo/src/components/Gallery/index.tsx, when a package is selected,
show the filtered tile count as '8 results' (use the actual number, singular for 1)
and a visible native button labeled 'Clear filter' near the Filter heading above
the package links. Clear the query via the existing Next router. Keep the controls
compact on mobile. Preserve the grid and the existing filter links.""",
    ),
    "DEV-124": (
        "bars",
        """Label the letters below the bars in the Bars example
In packages/visx-demo/src/sandboxes/visx-bars/Example.tsx render one SVG text label
per bar, F through Z in data order. Center the letter under the bar, on a common
baseline in the existing bottom margin. Use legible, high-contrast labels that fit
at 350px chart width without overlapping. Preserve the existing bars and events.""",
    ),
    "DEV-125": (
        "nav",
        """Highlight the current page in the top navigation
In packages/visx-demo/src/components/NavItem.tsx use the Next pages router to show
the active internal link with a visible red underline and stronger weight. Match its
pathname exactly, ignoring query parameters. Leave external links and layout alone.
Mark only the active link with aria-current="page".""",
    ),
}
GUIDANCE = """Inspect the file first. Keep the patch focused on that file. Run git diff --check
and inspect the diff. The controller runs the browser checks. Skip installs and full builds.
End with a brief PR summary and what you checked. Do not commit or push."""


def wait_for_ready(ticket, sid, progress):
    """Report milestones as the controller records them, until the turn is ready."""
    started = False
    deadline = time.monotonic() + 600
    heartbeat = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = remote("status", sid)
        if state.get("sandbox_id") and not started:
            started = True
            progress(
                ticket,
                f"Sandbox ready at visx {state['head'][:7]} · Claude is working on the ticket",
                f"Sandbox {state['sandbox_id']} · Claude Agent SDK · dev server on port 3000\n"
                "OutboundPolicy · Anthropic key injection (Beta)",
            )
        if state["status"] == "ready":
            return state
        if state["status"] != "running":
            raise RuntimeError(state["error"])
        if time.monotonic() >= heartbeat:
            progress(ticket, "Still running · waiting for results")
            heartbeat = time.monotonic() + 20
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for results. Check devai status {sid}")


def main():
    """Build once, run the tickets in parallel and open a PR for each one that ends ready."""
    started = time.monotonic()

    def progress(ticket, message, detail="", style="cyan"):
        # One print per update keeps concurrent tickets' output together.
        line = Text()
        line.append(f"  {time.monotonic() - started:4.0f}s   ", style="dim")
        line.append(ticket.ljust(10), style=f"bold {style}")
        line.append(message, style="default")
        for row in detail.splitlines():
            for part in wrap(row, width=max(30, console.width - 20), break_on_hyphens=False):
                line.append("\n" + " " * 20 + part, style="dim")
        console.print(line)

    console.print("\n[bold]01   Prepare once[/]   ·   airbnb/visx\n")
    progress("Build", "Checking the prepared checkout", "build_base · pull, build and snapshot if needed")
    base = remote("build_base")
    head = base.get("unchanged") or base["head"]
    progress("Ready", f"Prepared checkout · {head[:7]}", base.get("image", "Reusing the saved Image"))

    console.print("\n[bold]02   Run in parallel[/]   ·   one private PR per ready ticket\n")
    for ticket, (_, task) in TICKETS.items():
        console.print(f"  [bold]{ticket}[/]   {task.splitlines()[0]}")
    console.print()
    results = {}

    def run_ticket(ticket):
        view, task = TICKETS[ticket]
        sid = remote("start_session", prompt=f"{ticket} {task}\n{GUIDANCE}", user="demo", view=view)["sid"]
        # Print the session ID so an interrupted run can be finished by hand.
        progress(ticket, f"Starting a Sandbox · session {sid}", "start_session → Dict → agent_turn.spawn()")
        state = wait_for_ready(ticket, sid, progress)
        progress(
            ticket,
            "Playwright passed on desktop and mobile",
            f"{state['checks']['desktop']['detail']}\nCheckpoint Image {state['checkpoint']}",
            "green",
        )
        progress(
            ticket,
            "Pushing the branch and opening the PR",
            f"GitHub publisher · saved files on the Volume → branch devai/{sid}",
        )
        url = github().pr.remote(sid)
        progress(ticket, "PR opened · #" + url.rsplit("/", 1)[-1], url, "green")
        return url

    with ThreadPoolExecutor(max_workers=len(TICKETS)) as pool:
        jobs = {pool.submit(run_ticket, ticket): ticket for ticket in TICKETS}
        for job in as_completed(jobs):
            ticket = jobs[job]
            try:
                results[ticket] = job.result()
            except Exception as exc:  # noqa: BLE001 - one ticket's failure must not stop the others
                progress(ticket, f"Stopped · {exc}", style="red")

    console.print(
        f"\n[bold]{len(results)} of {len(TICKETS)} PRs opened[/]   ·   {time.monotonic() - started:.0f}s\n"
    )
    for ticket, url in sorted(results.items()):
        console.print(f"  [bold green]{ticket}[/]   {url}")
    if len(results) != len(TICKETS):
        raise SystemExit("\nInspect a stopped ticket with devai status <session ID>")


if __name__ == "__main__":
    main()
