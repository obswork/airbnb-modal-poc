"""Records kept in the Modal Dict. Optional session fields appear as the ticket progresses."""

from typing import Any, Literal, NotRequired, Required, TypedDict


class PreparedBase(TypedDict):
    image: str
    head: str
    created: float
    runtime: str
    # Added once the snapshot's screenshots are saved, before the record is published.
    baseline: NotRequired[str]


class Session(TypedDict, total=False):
    sid: Required[str]
    user: Required[str]
    title: Required[str]
    view: Required[str]
    # running → ready or failed. revise → running again. devai pr: ready → completed.
    status: Required[Literal["running", "ready", "failed", "completed"]]

    # The Sandbox and cumulative changes survive follow-up turns.
    head: str
    baseline: str
    sandbox_id: str
    checkpoint: str
    patch: bytes
    agent_session_id: str

    # The latest turn: Claude's result, one browser check per size, or an error.
    result: dict[str, Any]
    checks: dict[str, dict[str, Any]]
    error: str

    # Set once devai pr has pushed the branch and opened the PR.
    pr: str
