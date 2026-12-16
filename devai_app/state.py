"""Records kept in the Modal Dict. Optional session fields appear as the ticket progresses."""

from typing import Any, Literal, Required, TypedDict


class AgentImage(TypedDict):
    image: str
    head: str
    builder_image: str


class Session(TypedDict, total=False):
    sid: Required[str]
    user: Required[str]
    title: Required[str]
    view: Required[str]
    # running → ready or failed. steer → running. pr: ready → completed.
    status: Required[Literal["running", "ready", "failed", "completed"]]

    # The commit and Agent Image the session started on.
    head: str
    agent_image: str
    sandbox_id: str
    agent_session_id: str

    # The latest turn.
    result: dict[str, Any]
    checks: dict[str, dict[str, Any]]
    error: str

    branch: str
    compare: str
    pr: str
