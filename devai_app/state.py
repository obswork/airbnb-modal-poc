"""Records shared by the controller, CLI and publisher; optional fields follow the session lifecycle."""

from typing import Any, Literal, NotRequired, Required, TypedDict


class PreparedBase(TypedDict):
    image: str
    head: str
    created: float
    runtime: str
    baseline: NotRequired[str]


class BrowserCheck(TypedDict):
    ok: bool
    detail: str


class AgentResult(TypedDict):
    agent_session_id: str
    model: str
    model_usage: dict[str, Any]
    cost_usd: float | None
    stream_deltas: int
    ok: bool
    summary: str | None


class WorkspaceInfo(TypedDict):
    mode: Literal["base", "cold", "restore", "live"]
    setup_s: NotRequired[float]


class Session(TypedDict, total=False):
    # Created before the first worker is dispatched.
    sid: Required[str]
    user: Required[str]
    branch: Required[str]
    fork: Required[str | None]
    base_image: Required[str]
    prepared_head: Required[str]
    prepared_baseline: Required[str | None]
    created_at: Required[float]
    started_at: Required[float]
    view: Required[str]
    status: Required[Literal["running", "failed", "awaiting_review", "awaiting_publish", "completed"]]

    # Workspace and cumulative changes survive follow-up turns.
    head: str
    sandbox_id: str
    workspace: WorkspaceInfo
    baseline: str
    checkpoint: str
    commit: str
    patch: bytes
    agent_session_id: str
    cost_usd: float

    # Results and timestamps describe the latest turn.
    result: AgentResult
    checks: dict[str, BrowserCheck]
    passed: bool
    evidence: bool
    error: str | None
    agent_at: float
    agent_done_at: float
    http_at: float
    ready_at: float
    failed_at: float

    # Present only when publishing is configured or has happened.
    github_user: str
    stage: bool
    title: str
    published: str
    published_at: float
    reviewed: str
    pr: str
