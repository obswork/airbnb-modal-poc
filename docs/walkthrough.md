# DevAI demo and code walkthrough

Follow one ticket from submission to a reviewed PR. The other two tickets run the
same workflow in separate sandboxes. Use the prepared environment as the starting
point, then explain how it was built if the audience wants that detail.

## Before presenting

Run these commands from the repository root. `experiments` is the environment used
for this demo; the GitHub target must already be configured at deployment as
described in the [README](../README.md#optional-github-publishing).

```bash
source .venv/bin/activate
export MODAL_ENVIRONMENT=experiments
modal profile current
./devai build
./devai login
```

Let the build finish before presenting. Complete the GitHub device login in your
terminal and browser. The publisher keeps its login in container memory, so a
replacement container or redeployment can require another login. Log in shortly
before the demo, after any deployment work.

Start the full demo:

```bash
python -m devai_app.demo --verbose
```

This checks the prepared base, submits three tickets in parallel, waits for their
results, and opens a private PR for each passing change. The tickets add a gallery
result count and clear button, bar labels, and active navigation styling.

The demo submits each ticket with `--stage`. It then checks the patch and
screenshots locally before publishing the branch, compares the GitHub diff with
the saved patch, and opens the PR. A staged session during this run is expected;
the local demo process is responsible for continuing it through publication.

| Invocation | Behavior |
| --- | --- |
| `python -m devai_app.demo` | Wait, check, publish, and open PRs. |
| `python -m devai_app.demo --no-publish` | Dispatch only; these sessions have no GitHub target. |
| `python -m devai_app.demo --stage` | Dispatch only; leave publishing to manual commands. |
| `python -m devai_app.demo review` | Inspect the latest saved batch and download available artifacts. |

Keep `devai-review/batch-*.json` until the walkthrough is finished. It contains the
session IDs used by `review`. Deleting local files does not stop remote sessions,
but recovering a batch is easier when its receipt is still available.

## Open the previews

Each ticket has its own app preview. Find its session ID in the demo output or the
latest `devai-review/batch-*.json`, then open it from the same environment:

```bash
./devai preview "<session ID>"
```

The command opens your browser and restores the saved workspace if its sandbox
has exited. It opens the homepage initially; navigate within that tab to inspect
the ticket's change:

| Ticket | Where to look |
| --- | --- |
| DEV-123 | `/gallery`: select the `axis` filter to see the result count and **Clear filter** button. |
| DEV-124 | `/bars`: look for the letters below the bars. |
| DEV-125 | Navigate from Home to Gallery and watch the active navigation underline. |

For the recorded before/after screenshots, download the latest batch's artifacts
and open the local folder:

```bash
python -m devai_app.demo review
open devai-review
```

Each `<session ID>/<commit prefix>/` folder contains desktop/mobile before/after
images, `checks.json`, and `change.patch`. Published PRs also include screenshots.

## Presentation route

Keep [controller.py](../devai_app/controller.py) open as the main thread. Return to
`agent_turn` after each detour so the audience can see where the operation fits.

| Stop | Show | Explain |
| --- | --- | --- |
| 1 | `controller.start_session` | A ticket gets an ID and a durable record, then its first turn is dispatched. |
| 2 | `controller.agent_turn` | The complete workflow: workspace, baseline, agent, checkpoint, review, outcome. |
| 3 | `workspace.open_workspace` | A new ticket prepares a branch; a restored ticket keeps its checkpoint and Git base. |
| 4 | `sandbox.agent.run` | The SDK runs or resumes Claude against `/code`. |
| 5 | `controller.checkpoint` and `collect_review` | Save edits before checks, then collect evidence for that revision. |
| 6 | `demo.publish` and `GitHub.publish` / `GitHub.pr` | Verify the staged result and publish through a separate trusted component. |

For a short walkthrough, show the first five stops and finish with a diff and
screenshots. For the full demo, finish at one of the newly opened PRs. Keep the
prepared-image refresh logic and detailed GitHub API calls for follow-up questions.

### 1. Submit a ticket

In `start_session`, point to the initial record and `agent_turn.spawn(sid, prompt)`.
The local command gets a session ID while the worker continues remotely. Each
session stores the prepared image and Git revision it started from.

[State definitions](../devai_app/state.py) distinguish the fields created at
submission, the workspace and checkpoint fields retained across turns, and the
results belonging to the latest turn. The session ID stays stable; the sandbox
ID can change after restoration.

### 2. Show the whole turn

Read the calls in `agent_turn` before opening their implementations:

1. Reuse a live sandbox or `restore_workspace`.
2. `ensure_baseline` for before-images of the starting checkout.
3. `run_agent` for the requested change.
4. `checkpoint` to save the cumulative edits and conversation files.
5. `collect_review` for checks, screenshots, and review files.
6. `finish_turn` to choose review, publication, or failure status.

This is the orchestration. The remaining functions explain individual steps.

### 3. Open or restore the workspace

Open [workspace.py](../devai_app/workspace.py) at `open_workspace`. Its result
contains the sandbox, starting Git commit, and startup timing. Back in the
controller, `restore_workspace` explicitly adopts that metadata into the session.

A new ticket starts from the prepared image, updates upstream, creates its branch,
switches from `SETUP` to `INFERENCE`, and starts the dev server. A restored ticket
starts from its saved checkpoint under `INFERENCE`, keeps the original Git base,
and skips repository setup.

The policies make the boundary visible: setup allows GitHub and the package
registries; inference allows the model provider and blocks other outbound traffic.
The provider header is supplied outside the sandbox through
[Modal secret injection](https://modal.com/docs/guide/outbound-policies). Any
process inside the sandbox can still use that authenticated provider route.

The server is launched through the sandbox's waiting Bash entrypoint.
`wait_for_page` separately waits for the port and first compiled page. During an
agent turn, that readiness work overlaps the agent process.

### 4. Run the agent

Open [sandbox/agent.py](../devai_app/sandbox/agent.py) at `run`. Show the checkout
path, tool list, turn/budget limits, and `resume` argument. A new SDK process runs
for each turn; follow-ups receive the previous agent session ID.

The runner emits one JSON result with its summary, session ID, usage, and success
flag. The controller collects that result even if the preview fails, so a broken
page does not automatically discard the agent's edits.

### 5. Save changes and collect evidence

Back in `checkpoint`, show the local Git commit, cumulative patch, and filesystem
snapshot. Git records the changed files; the snapshot also preserves the
workspace and the SDK conversation files needed for a later turn. This uses a
[filesystem snapshot](https://modal.com/docs/guide/sandbox-snapshots), so restoring
starts new processes rather than continuing a suspended dev server.

Then open `collect_review`. It checks the cumulative diff, captures browser
results, and writes the patch and checks beside the screenshots. The controller
commits those files to the shared Volume before marking evidence available.

There are two browser layers:

- [capture.py](../devai_app/sandbox/capture.py) owns navigation, viewport setup,
  screenshots, cleanup, and optional preparation/check callbacks.
- [visx_checks.py](../devai_app/sandbox/visx_checks.py) owns the demo's routes,
  selectors, interactions, and ticket-specific assertions.

The browser runs inside the sandbox. The controller copies its output into the
review Volume; the sandbox itself does not mount that Volume. Show one before/after
pair and its `checks.json`. These are targeted demo checks, not a substitute for
independent CI on arbitrary agent changes.

`finish_turn` preserves useful partial work: a failed turn with new edits can
still reach `awaiting_review`, with `passed=false` and an error. Status alone is
not proof that a change passed.

### 6. Publish through the trusted component

Open [demo.py](../devai_app/demo.py) at `publish` to show the local review gate,
then [github.py](../devai_app/github.py) at `GitHub.publish` and `GitHub.pr`.

The publisher reads the prepared file changes from the Volume, verifies the
configured private repository and branch state, and writes the branch through
GitHub's API. It does not run the sandbox's scripts with GitHub credentials.

After publishing, `diff` retrieves the GitHub patch and records which published
revision was reviewed. PR creation checks that receipt and the branch head again,
then attaches the screenshots. The normal demo performs this sequence for each
passing ticket and prints the PR URLs.

## Optional: demonstrate a follow-up and restore

Use a separate session without publishing, so this example remains editable after
its first turn:

```bash
./devai start --no-publish "Change the heading above the homepage benefits list to 'Why visx?'"
```

Set `sid` to the returned ID. Wait for `awaiting_review` and inspect `passed` before
continuing:

```bash
sid="<session ID>"
./devai status "$sid"
./devai diff "$sid"
./devai sleep "$sid"
./devai revise "$sid" "Change that heading to 'Why build with visx?'"
./devai status "$sid"
```

After the second turn finishes, show that `workspace.mode` is `restore`, the
sandbox ID changed, and the agent session ID stayed the same. The patch remains
relative to the ticket's original Git base. Use `./devai artifacts "$sid"` to
fetch its screenshots and checks.

## Optional: explain preparation and packaging

There are three filesystem states worth distinguishing:

| State | Created by | Contents |
| --- | --- | --- |
| Runtime image | [runtimes.py](../devai_app/runtimes.py) | Node, SDK, browser dependencies, and sandbox runners; no visx checkout. |
| Prepared base | `build_base` / `snapshot_base` | Built visx checkout and dependencies, validated with baseline screenshots. |
| Ticket checkpoint | `checkpoint` | That ticket's cumulative edits and conversation files. |

`build_base` reads the runtime, selects a reusable checkout, refreshes/snapshots it,
validates the new image, and only then publishes the new base record. A failed
baseline leaves the prior record in place.

The four clocks do different jobs:

| Setting | Purpose |
| --- | --- |
| `REFRESH_POLL_MINUTES`: 30 minutes | How often the scheduled refresh checks for activity. |
| `REFRESH_ACTIVE_WINDOW`: 24 hours | How long a newly started ticket keeps scheduled refresh enabled. |
| `BASE_SNAPSHOT_INTERVAL`: 24 hours | Renew an unchanged checkout's snapshot after this age; before it, return early. |
| `MAX_BASE_REUSE_AGE`: 29 days | Rebuild from the runtime before the default 30-day snapshot expiry. A changed runtime or explicit cold build also forces this path. |

Snapshot retention is documented in [Modal's current guide](https://modal.com/docs/guide/sandbox-snapshots).

For packaging, show [__init__.py](../devai_app/__init__.py) and
[app.py](../devai_app/app.py). The initializer registers the controller and
publisher on one shared app. Relative imports and module-mode deployment let
Modal include the containing package automatically, following its
[project-structure guide](https://modal.com/docs/guide/project-structure).

```bash
modal deploy -m devai_app.app
```

The runtime builder copies only `devai_app/sandbox/` to `/opt/runner/sandbox`.
Inside the sandbox, `python3 -m sandbox.agent` and
`python3 -m sandbox.visx_checks` use separate SDK/browser dependency paths. The
standalone runner package does not import the controller or publisher.

After changing sandbox runner code, rebuild the runtime and prepared base before
starting fresh tickets. Deployment/configuration instructions live in the
[README](../README.md#session-and-deployment-commands).

## If the demo stops before opening PRs

First inspect the terminal error and the existing batch:

```bash
python -m devai_app.demo review
```

- **`Run devai login first`:** run `./devai login` in this environment. Passing
  tickets remain staged; starting the demo again creates new tickets.
- **`awaiting_publish`:** the branch has not yet been published. In an automatic
  run, inspect the local demo's output to see why it stopped.
- **`awaiting_review` with `passed=false`:** review the error, patch, and checks
  before requesting a correction.
- **No local batch receipt:** `review` cannot discover the batch. If you kept the
  session IDs, `status`, `diff`, and `artifacts` can still retrieve remote results.

To finish an already-passing staged ticket after resolving the blocker, review
its patch and artifacts first, then publish and review the GitHub diff before
opening the PR:

```bash
sid="<staged session ID>"
./devai status "$sid"
./devai diff "$sid"
./devai artifacts "$sid"
./devai publish "$sid"
./devai diff "$sid"
./devai pr "$sid"
```

## Verification commands

```bash
python -m pytest -q
ruff check .
ruff format --check .
```

These exercise local behavior and package registration with cloud operations
mocked. For the separate paid end-to-end check, including checkpoint restoration:

```bash
python -m devai_app.smoke --live --restore
```

The smoke test checks agent execution, browser evidence, restricted egress,
conversation continuity, and the cumulative patch. It does not publish to GitHub;
use the full demo to validate branch and PR creation.
