"""Publish the visx runtime without a checkout or credentials."""

import argparse

import modal

SDK = "0.2.193"

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()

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
        )
        .add_local_file("agent.py", "/opt/agent/agent.py", copy=True)
    )
    image.build()
    image.publish("devai-visx:node24")
    print("visx runtime published")
