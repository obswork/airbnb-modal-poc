"""Local CLI. Call the deployed controller and GitHub publisher."""

import argparse
import json
import os
import subprocess
import sys
import webbrowser
from urllib.parse import urlencode

import modal

from .app import NAME
from .sandbox.visx_checks import VIEWS

# Commands that take only a session ID.
SESSION_COMMANDS = {
    "status": "Show session state, the latest result and usage",
    "diff": "Show all changes since the session started",
    "preview": "Open the running app in your browser",
    "pull": "Apply the patch to a clean local checkout and close the session",
    "sleep": "Release the Sandbox and keep the checkpoint",
    "stop": "Discard the remote Sandbox and close the session",
}


def remote(name, *args, **kwargs):
    """Call a deployed Function by name and wait for its return value."""
    # Local controller edits take effect only after deployment.
    return modal.Function.from_name(NAME, name).remote(*args, **kwargs)


def github():
    """Look up the deployed publisher class."""
    return modal.Cls.from_name(NAME, "GitHub")()


def main():
    """Dispatch a CLI command and handle local steps such as opening a preview or applying a patch."""
    parser = argparse.ArgumentParser(description="Run coding tasks in a remote visx checkout on Modal.")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("login", help="Authorize the private GitHub App in your browser")
    commands.add_parser("build", help="Prepare or refresh the visx checkout")
    start = commands.add_parser("start", help="Start a background task and print the session ID")
    start.add_argument("prompt", help="Describe the change to make")
    start.add_argument("--check", choices=list(VIEWS), default="home", help="visx view to capture and test")
    revise = commands.add_parser("revise", help="Request changes in the same session")
    revise.add_argument("sid", help="Session ID")
    revise.add_argument("prompt", help="Describe what to change")
    pr = commands.add_parser("pr", help="Push the branch and open a PR in the private copy")
    pr.add_argument("sid", help="Session ID")
    pr.add_argument("--summary", default="", help="Add a short description above the checks and images")
    for name, summary in SESSION_COMMANDS.items():
        commands.add_parser(name, help=summary).add_argument("sid", help="Session ID")
    args = parser.parse_args()

    match args.cmd:
        case "build":
            print(json.dumps(remote("build_base")))
        case "start":
            user = os.getenv("DEVAI_USER") or os.getenv("USER", "unknown")
            print(json.dumps(remote("start_session", prompt=args.prompt, user=user, view=args.check)))
        case "revise":
            print(json.dumps(remote("revise", args.sid, args.prompt)))
        case "status":
            print(json.dumps(remote("status", args.sid), indent=2))
        case "diff":
            sys.stdout.buffer.write(remote("review", args.sid))
        case "login":
            # remote_gen streams GitHub's one-time code first, then the signed-in account.
            # The publisher keeps polling GitHub while you approve.
            print("Open https://github.com/login/device and enter this code:", file=sys.stderr)
            for line in github().login.remote_gen():
                print(line)
        case "pr":
            print(github().pr.remote(args.sid, args.summary))
        case "preview":
            # Resume may replace an idle Sandbox. Resolve the live one by its stable
            # session name before requesting a token for this instance's port 3000.
            remote("resume", args.sid)
            auth = modal.Sandbox.from_name(NAME, "session-" + args.sid).create_connect_token(port=3000)
            # Modal exchanges the query parameter for a cookie. Open the URL directly
            # to keep the token out of terminal output.
            url = auth.url.rstrip("/") + "/?" + urlencode({"_modal_connect_token": auth.token})
            if not webbrowser.open_new_tab(url):
                raise SystemExit("Browser launch failed. URL withheld.")
        case "pull":
            # Apply from the repository root. In a subdirectory, git apply skips files outside it.
            root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
            patch = remote("review", args.sid)
            if subprocess.run(["git", "apply", "-"], input=patch, cwd=root, check=False).returncode:
                raise SystemExit(
                    "Patch did not apply. Use a visx checkout at the head shown by devai status."
                )
            remote("stop", args.sid)
            print("Applied locally. Review with git diff.")
        case "sleep" | "stop":
            remote(args.cmd, args.sid)
