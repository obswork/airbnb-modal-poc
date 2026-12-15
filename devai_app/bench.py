"""Measure cold and prepared workspace startup without running Claude."""

import json
import sys
from datetime import UTC, datetime, timedelta

import modal

APP = "airbnb-devai-poc"


def costs() -> None:
    """Print Sandbox costs grouped by developer, session and base repository."""
    now = datetime.now(UTC)
    since = now.replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
    # Group by session because a restore assigns a new Sandbox ID.
    app = modal.App.lookup(APP)
    for group in app.sandboxes.stats(since=since, group_by_tags=["user", "session", "base"]):
        print(group.tags, group.cost, group.cost_by_resource)


def benchmark() -> None:
    """Print setup and first-page timings for a cold start and a prepared start."""
    measure = modal.Function.from_name(APP, "benchmark_start")
    for cold in (True, False):
        print(json.dumps(measure.remote(cold=cold)), flush=True)


if __name__ == "__main__":
    match sys.argv[1:]:
        case []:
            benchmark()
        case ["costs"]:
            costs()
        case _:
            raise SystemExit("Usage: python -m devai_app.bench [costs]")
