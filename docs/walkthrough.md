# Follow one ticket

Start in `devai_app/controller.py` at `start_session`, then follow `agent_turn`. The file puts
those two functions first, followed by their steps. Bring in the prepared image
when the ticket needs a workspace; the scheduled refresh is a later topic.

## 1. Submit and dispatch

`start_session` records the ticket and the prepared environment it starts from,
then dispatches `agent_turn`. `devai_app/state.py` names the fields created at submission,
added during execution, and used only for publishing.

## 2. Open the workspace

`agent_turn` reuses a running sandbox or calls `restore_workspace`. That helper
adopts the explicit `Workspace` result from `workspace.open_workspace`:
the sandbox, starting Git commit, and startup timing.

In `devai_app/workspace.py`, show the two paths:

- A new ticket updates the prepared checkout, creates its branch, restricts
  outbound access, and starts the dev server.
- A restored ticket starts from its checkpoint with restricted access already
  in place. It keeps the original Git base and skips repository setup.

`wait_for_page` waits for the server and the first compiled page. The sandbox
startup itself does not wait for compilation.

## 3. Run, checkpoint, review

Back in `agent_turn`, follow these calls in order:

1. `ensure_baseline`: reuse screenshots only if their Git base matches; otherwise
   capture this ticket's starting checkout.
2. `run_agent`: invoke `devai_app/sandbox/agent.py`, collect its result, and retain any preview errors.
3. `checkpoint`: save the cumulative patch and filesystem before browser checks.
4. `collect_review`: check whitespace, capture browser evidence, and save review
   files. Prepare publishing data only when the turn has no errors.
5. `finish_turn`: choose failure, review, or publish status. A failed turn that
   produced new edits can still be reviewed and revised.

Screenshot mechanics live in `devai_app/sandbox/capture.py`. It takes a URL, output path,
viewport, and optional preparation/check callbacks. `devai_app/sandbox/visx_checks.py` owns the
demo routes, selectors, interactions, and ticket-specific acceptance tests.
The controller invokes that demo runner inside the sandbox, then copies its
outputs into the review Volume.

For the short walkthrough, stop here with a diff and screenshots. For session
continuity, show `revise`, `end_session(..., "sleep")`, and `resume`. Open
`devai_app/github.py` only when explaining optional publishing.

## 4. Explain the prepared environment

`devai_app/runtimes.py` publishes the tools and runner scripts. `build_base` uses that runtime
to prepare visx, validate the resulting snapshot, and advertise it for new tickets.
Its order is: choose a reusable checkout, refresh/snapshot it, capture the baseline,
then publish the record. A failed baseline leaves the previous record in place.

The four clocks have different jobs:

| Setting | Purpose |
| --- | --- |
| `REFRESH_POLL_MINUTES`: 30 minutes | Scheduled refresh frequency. |
| `REFRESH_ACTIVE_WINDOW`: 24 hours | How long new-ticket activity keeps scheduled refresh enabled. |
| `BASE_SNAPSHOT_INTERVAL`: 24 hours | Renew an unchanged checkout's snapshot after this age. Before it, an unchanged checkout returns early. |
| `MAX_BASE_REUSE_AGE`: 29 days | Stop reusing an old snapshot and rebuild from the runtime. A runtime change or explicit cold build also forces this path. |

The age guard precedes Modal's default 30-day filesystem snapshot expiry. See
[Modal snapshot retention](https://modal.com/docs/guide/sandbox-snapshots).

## Boundaries and verification

The controller owns shared state and review storage. The sandbox runs the agent,
dev server, and browser. The publisher owns GitHub access. These are separate
responsibilities even though their orchestration is ordinary Python.

The `devai_app` initializer registers the controller and publisher. Deploy with
`modal deploy -m devai_app.app`; Modal automatically includes the containing
package. `devai_app/runtimes.py` copies only the standalone `sandbox` subpackage
into the sandbox runtime. See [Modal project structure](https://modal.com/docs/guide/project-structure).

Local tests cover snapshot decisions, startup/restore behavior, partial-failure
review, cancellation during startup, baseline publication, and browser capture.
They use [local Function invocation](https://modal.com/docs/sdk/py/latest/Function#local)
with cloud operations mocked. They do not establish that a deployed runtime,
network policy, model call, or GitHub publication works end to end.

To deploy this refactor, rebuild the runtime, deploy the controller, build the
prepared environment, and start fresh tickets. Previously saved sandboxes are
outside this refactor's support scope.
