"""Modal resources shared by the controller and GitHub publisher."""

import modal

from .state import Session

NAME = "airbnb-devai-poc"

# Modal automatically includes devai_app for Functions defined in this package.
app = modal.App(NAME, image=modal.Image.debian_slim())

# Successive CLI calls can land in different containers. A named Dict gives all of them
# the same prepared checkout (base:visx) and developer sessions (session:<sid>).
db = modal.Dict.from_name(NAME, create_if_missing=True)
reviews = modal.Volume.from_name(NAME + "-reviews", version=2, create_if_missing=True)


def load(sid: str) -> Session:
    """Read a session record. A stopped or unknown session raises KeyError."""
    return db["session:" + sid]


def save(state: Session) -> None:
    db["session:" + state["sid"]] = state
