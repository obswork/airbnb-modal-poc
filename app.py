"""Shared Modal resources for DevAI."""

from pathlib import Path

import modal

NAME = "airbnb-devai-poc"

controller_image = modal.Image.debian_slim().add_local_python_source("app")
app = modal.App(NAME, image=controller_image)

# Successive CLI calls can land in different containers. A named Dict gives all of them
# the same prepared checkout (base:visx) and developer sessions (session:<sid>).
db = modal.Dict.from_name(NAME, create_if_missing=True)
reviews = modal.Volume.from_name(NAME + "-reviews", version=2, create_if_missing=True)


class DevAIError(RuntimeError):
    """A controller-authored message safe to show in status, without raw command output."""


def screenshots(state: dict) -> dict[str, bytes]:
    """Pair the original checkout with the exact Sandbox commit under review."""
    # A warm reader needs reload() to see another container's commit to the Volume.
    reviews.reload()
    after = Path("/reviews") / state["sid"] / state["commit"]
    images = {}
    for label, folder in [("before", Path(state["baseline"])), ("after", after)]:
        for size in ("desktop", "mobile"):
            images[f"{label}-{size}.png"] = (folder / state["view"] / f"{size}.png").read_bytes()
    return images
