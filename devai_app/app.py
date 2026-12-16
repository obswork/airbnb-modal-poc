"""Modal resources shared by every Function."""

import modal

from .state import Session

NAME = "airbnb-devai-poc"

app = modal.App(NAME, image=modal.Image.debian_slim())

db = modal.Dict.from_name(NAME, create_if_missing=True)
reviews = modal.Volume.from_name(NAME + "-reviews", version=2, create_if_missing=True)


def load(sid: str) -> Session:
    """Read a session record. A stopped or unknown session raises KeyError."""
    return db["session:" + sid]


def save(state: Session) -> None:
    db["session:" + state["sid"]] = state
