"""Run this checkout on Modal without redeploying or publishing to GitHub."""

import argparse
import time
from typing import Any

import modal

from .controller import app, end_session, review, revise, start_session, status


def verify(sid: str, heading: str) -> dict[str, Any]:
    state = status.remote(sid)
    for _ in range(150):
        if state["status"] != "running":
            break
        time.sleep(2)
        state = status.remote(sid)
    assert state["status"] == "awaiting_review", (state["status"], state.get("error"))
    assert state["passed"] and state["evidence"], (state.get("error"), state.get("checks"))
    result = state["result"]
    assert result["model"] in result["model_usage"], "Check which model handled the turn"
    assert result["stream_deltas"] > 0 and result["cost_usd"] is not None
    diff = review.remote(sid).decode()
    assert "Here are the advantages of visx:" in diff and heading in diff

    sandbox = modal.Sandbox.from_id(state["sandbox_id"])
    check = sandbox.exec(
        "bash",
        "-ec",
        """
test -z "${ANTHROPIC_API_KEY-}${ANTHROPIC_AUTH_TOKEN-}${GITHUB_TOKEN-}${GH_TOKEN-}"
test -s /etc/modal/sandbox-egress-ca.crt
test -s "$NODE_EXTRA_CA_CERTS"
for host in github.com registry.npmjs.org example.com; do
  if curl -s --max-time 5 "https://$host/" -o /dev/null; then exit 1; fi
done
""",
    )
    assert check.wait() == 0, "Credential, CA or network check failed"
    print(
        state["workspace"], heading, result["stream_deltas"], "deltas, USD", result["cost_usd"], flush=True
    )
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True, help="uses Modal and Anthropic")
    parser.add_argument("--restore", action="store_true", help="replace the Sandbox between edits")
    args = parser.parse_args()

    with app.run():
        task = (
            "In packages/visx-demo/src/pages/home.tsx replace only 'Here are the advantages of visx:' "
            "with 'Why choose visx?' and run git diff --check."
        )
        start = start_session.remote(prompt=task, user="smoke", publish=False)
        print(start, flush=True)
        sid = start["sid"]
        try:
            first = verify(sid, "Why choose visx?")
            if args.restore:
                end_session.remote(sid, "sleep")
            revise.remote(
                sid, "Change only that same heading to 'Why build with visx?' and check the diff."
            )
            second = verify(sid, "Why build with visx?")
            assert first["agent_session_id"] == second["agent_session_id"]
            assert (first["sandbox_id"] != second["sandbox_id"]) == args.restore
            assert first["checkpoint"] != second["checkpoint"]
            print("PASS — streamed inference, restricted egress, shared session and cumulative diff")
        finally:
            end_session.remote(sid, "stop")
