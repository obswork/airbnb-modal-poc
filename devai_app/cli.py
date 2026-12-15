"""Local CLI. Call the deployed controller and GitHub publisher."""

import argparse
import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import modal

from .sandbox.visx_checks import VIEWS

APP = "airbnb-devai-poc"


def remote(name, *args, **kwargs):
    """Call a deployed Function by name and wait for its return value."""
    # Local controller edits take effect only after deployment.
    return modal.Function.from_name(APP, name).remote(*args, **kwargs)


def login(github):
    """Show only GitHub's one-time human prompt, directly in an interactive terminal."""
    if not sys.stderr.isatty():
        raise SystemExit("Run devai login in an interactive terminal")
    # remote_gen streams the prompt first. The publisher keeps polling GitHub while you approve.
    flow = github.login.remote_gen()
    code = next(flow)
    print("Open https://github.com/login/device and enter the code below.", file=sys.stderr)
    sys.stderr.write(f"\r{code} ")
    sys.stderr.flush()
    try:
        account = next(flow)
        next(flow, None)
    finally:
        sys.stderr.write("\r\033[2K")
        sys.stderr.flush()
    print(account)


def main():
    """Dispatch a CLI command and handle local steps such as opening a preview or applying a patch."""
    parser = argparse.ArgumentParser(description="Run coding tasks in a remote visx checkout on Modal.")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("login", help="Authorize the private GitHub App in your browser")
    commands.add_parser("logout", help="Forget the GitHub login in the publisher")
    commands.add_parser("build", help="Prepare or refresh the visx checkout")
    start = commands.add_parser("start", help="Start a background task and print the session ID")
    start.add_argument("prompt", help="Describe the change to make")
    start.add_argument(
        "--check",
        choices=list(VIEWS),
        default="home",
        help="Capture and test this visx view (default: home)",
    )
    mode = start.add_mutually_exclusive_group()
    mode.add_argument("--no-publish", action="store_true", help="Skip all GitHub writes for this session")
    mode.add_argument(
        "--stage", action="store_true", help="Wait for devai publish before each branch update"
    )
    revise = commands.add_parser("revise", help="Request changes in the same session")
    revise.add_argument("sid", help="Session ID")
    revise.add_argument("prompt", help="Describe what to change")
    pr = commands.add_parser("pr", help="Open a PR for the reviewed branch in the private copy")
    pr.add_argument("sid")
    pr.add_argument("--summary", default="", help="Add a short description above the checks and images")
    for name, summary in {
        "status": "Show session state, the latest result and usage",
        "diff": "Show all changes since the session started",
        "preview": "Open the running app in your browser",
        "sleep": "Release the Sandbox and keep the checkpoint",
        "pull": "Apply the patch to a clean local checkout and close the session",
        "publish": "Publish a staged change or retry after signing in again",
        "artifacts": "Download screenshots, checks and the patch for the latest turn",
        "stop": "Discard the remote workspace and close the session",
    }.items():
        commands.add_parser(name, help=summary, description=summary).add_argument("sid", help="Session ID")
    args = parser.parse_args()

    match args.cmd:
        case "build":
            print(json.dumps(remote("build_base")))
        case "start":
            if not args.prompt.strip():
                parser.error("Provide a task")
            user = os.getenv("DEVAI_USER") or os.getenv("USER", "unknown")
            result = remote(
                "start_session",
                prompt=args.prompt,
                user=user,
                publish=not args.no_publish,
                view=args.check,
                stage=args.stage,
            )
            print(json.dumps(result))
        case "revise":
            print(json.dumps(remote("revise", args.sid, args.prompt)))
        case "status":
            print(json.dumps(remote("status", args.sid), indent=2))
        case "diff":
            sys.stdout.buffer.write(remote("review", args.sid))
        case "artifacts":
            images = remote("artifacts", args.sid)
            folder = Path("devai-review") / args.sid / remote("status", args.sid)["commit"][:12]
            folder.mkdir(parents=True, exist_ok=True)
            for name, data in images.items():
                (folder / name).write_bytes(data)
            print(folder)
        case "login" | "logout" | "publish" | "pr":
            github = modal.Cls.from_name(APP, "GitHub")()
            match args.cmd:
                case "login":
                    login(github)
                case "logout":
                    github.logout.remote()
                case "publish":
                    print(github.publish.remote(args.sid))
                case "pr":
                    print(github.pr.remote(args.sid, args.summary))
        case "preview":
            # Resume may replace an idle Sandbox. Resolve the live one by its stable
            # session name before requesting a token for this instance's port 3000.
            remote("resume", args.sid)
            sb = modal.Sandbox.from_name(APP, "session-" + args.sid)
            auth = sb.create_connect_token(port=3000)
            # Modal exchanges the query parameter for a cookie. Open the URL directly
            # to keep the token out of terminal output.
            url = auth.url.rstrip("/") + "/?" + urlencode({"_modal_connect_token": auth.token})
            if not webbrowser.open_new_tab(url):
                raise SystemExit("Browser launch failed. URL withheld.")
        case "pull":
            # head is the base the laptop must match. revision identifies the edits
            # we applied so finish can detect a newer turn before deleting the session.
            head, revision, patch = remote("end_session", args.sid, "export")
            root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
            local = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
            dirty = subprocess.check_output(["git", "status", "--porcelain"])
            if dirty or local != head or Path(root) != Path.cwd():
                raise SystemExit(f"Run pull at the root of a clean checkout at {head}")
            subprocess.run(["git", "apply", "-"], input=patch, check=True)
            remote("end_session", args.sid, "finish", revision)
            print("Applied locally. Review with git diff.")
        case "sleep" | "stop":
            remote("end_session", args.sid, args.cmd)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
