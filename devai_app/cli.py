"""Local CLI. Keep session records in the Dict and call the deployed Functions."""

import argparse
import json
import os
import uuid

import modal

from .app import NAME, load, save
from .sandbox.visx_checks import VIEWS

SESSION_COMMANDS = {
    "status": "Show session state, the pushed branch, the latest result and usage",
    "stop": "Terminate the session's Sandbox",
}


def remote(name, *args, **kwargs):
    """Call a deployed Function by name and wait for its return value."""
    return modal.Function.from_name(NAME, name).remote(*args, **kwargs)


def submit(prompt: str, sid: str = "", *, user: str = "unknown", view: str = "home") -> dict[str, str]:
    """Save a new ticket, or a follow-up to an existing one, and start its turn in the background."""
    if sid:
        state = load(sid)
        if state["status"] not in {"ready", "failed"}:
            raise SystemExit("Session busy or completed")
        for field in ("result", "checks", "error"):
            state.pop(field, None)
    else:
        sid = uuid.uuid4().hex[:16]
        state = {"sid": sid, "user": user, "title": prompt.strip().splitlines()[0][:90], "view": view}
    state["status"] = "running"
    save(state)
    modal.Function.from_name(NAME, "agent_turn").spawn(sid, prompt)
    return {"sid": sid, "status": "running"}


def main():
    """Dispatch a CLI command."""
    parser = argparse.ArgumentParser(description="Run coding tasks in a remote visx checkout on Modal.")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("build", help="Prepare or refresh the visx checkout")
    start = commands.add_parser("start", help="Start a background task and print the session ID")
    start.add_argument("prompt", help="Describe the change to make")
    start.add_argument("--check", choices=list(VIEWS), default="home", help="visx view to capture and test")
    steer = commands.add_parser("steer", help="Send a follow-up instruction to the same session")
    steer.add_argument("sid", help="Session ID")
    steer.add_argument("prompt", help="Describe what to change")
    pr = commands.add_parser("pr", help="Open a PR for the pushed branch in the private copy")
    pr.add_argument("sid", help="Session ID")
    pr.add_argument("--summary", default="", help="Add a short description above the checks and images")
    for name, summary in SESSION_COMMANDS.items():
        commands.add_parser(name, help=summary).add_argument("sid", help="Session ID")
    args = parser.parse_args()

    match args.cmd:
        case "build":
            print(json.dumps(remote("build_agent_image")))
        case "start":
            user = os.getenv("DEVAI_USER") or os.getenv("USER", "unknown")
            print(json.dumps(submit(args.prompt, user=user, view=args.check)))
        case "steer":
            print(json.dumps(submit(args.prompt, args.sid)))
        case "status":
            print(json.dumps(load(args.sid), indent=2))
        case "pr":
            print(remote("pr", args.sid, args.summary))
        case "stop":
            modal.Sandbox.from_name(NAME, "session-" + args.sid).terminate()
