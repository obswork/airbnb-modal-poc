"""Publish the visx runtime without a checkout or credentials."""

from pathlib import Path

import modal

SDK = "0.2.193"
SANDBOX_SOURCE = Path(__file__).parent / "sandbox"

if __name__ == "__main__":
    # Tools are installed here, so no Sandbox needs Debian mirrors or PyPI.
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
        .add_local_dir(
            SANDBOX_SOURCE,
            "/opt/runner/sandbox",
            copy=True,
            ignore=lambda path: path.suffix != ".py",
        )
    )
    image.build()
    image.publish("devai-visx:node24")
    print("visx runtime published")
