"""Publish the visx runtime without a checkout or credentials."""

import argparse

import modal

SDK = "0.2.193"

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()

    # Even a cold benchmark starts with these tools. The builder snapshots visx separately.
    # Installing the SDK here keeps Debian mirrors and PyPI out of the Sandbox allowlist.
    image = (
        modal.Image.from_registry("node:24-bookworm")
        .apt_install("python3-pip")
        .run_commands(
            "mkdir /code",
            f"python3 -m pip install --target /opt/agent claude-agent-sdk=={SDK}",
        )
        .run_commands(
            "corepack enable && corepack prepare yarn@4.10.3 --activate",
            "python3 -m pip install --target /opt/review playwright==1.57.0",
            "PYTHONPATH=/opt/review python3 -m playwright install --with-deps --only-shell chromium",
        )
        # copy=True bakes the runner and browser modules into every snapshot.
        .add_local_file("capture.py", "/opt/review/capture.py", copy=True)
        .add_local_file("visx_checks.py", "/opt/review/visx_checks.py", copy=True)
        .add_local_file("agent.py", "/opt/agent/agent.py", copy=True)
    )
    image.build()
    image.publish("devai-visx:node24")
    print("visx runtime published")
