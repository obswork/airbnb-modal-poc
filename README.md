# DevAI

Run background coding tasks on [visx](https://github.com/airbnb/visx) from your terminal. Each ticket gets a [Modal Sandbox](https://modal.com/docs/guide/sandboxes) with Claude, the dev server and Playwright. Each ready change is pushed to a branch in your private copy. Steer it with follow-up instructions, then open the PR with one command.

![The devai CLI calls the control plane inside Modal: Functions and a Dict that holds session state. One Function runs hourly and, when visx has changed, creates a Build Sandbox whose outbound policy allows only GitHub and the Yarn registry. It clones and builds visx, and is snapshotted as the Agent Image. Another Function creates or restores an Agent Sandbox from that Image and runs Claude in it. The Agent Sandbox's outbound policy allows only the Anthropic API, with the key injected by Modal from a Secret. It saves its screenshots, the change and Claude's transcript to its own folder of a Volume, and restores from there. A third Function reads the screenshots and opens the PR in the private GitHub copy, using a GitHub token held as a Secret.](docs/architecture.png)

[Editable Excalidraw diagram](docs/architecture.excalidraw) · [Controller](devai_app/controller.py) · [Agent](devai_app/sandbox/agent.py) · [Demo checks](devai_app/sandbox/visx_checks.py) · [GitHub client](devai_app/github.py)

## Project layout

```text
devai                      # Small CLI launcher
devai_app/
  __init__.py              # Register the controller's Functions
  app.py                   # Shared Modal app, Dict, Volume and session helpers
  config.py                # Time limits and retention periods
  controller.py            # The three Modal Functions
  sandboxes.py             # Everything done in a Sandbox: build, start, run Claude, check
  state.py                 # Session and result records
  github.py                # Small GitHub client the controller calls
  cli.py                   # Local command implementations
  demo.py                  # Three-ticket demo
  runtimes.py              # Build and publish the builder Image
  sandbox/
    __init__.py            # Standalone package, no controller imports
    agent.py               # Claude runner
    visx_checks.py         # Browser capture and demo-specific checks
```

Following [Modal's project-structure guide](https://modal.com/docs/guide/project-structure),
application modules use relative imports and deploy with module mode. The package
initializer registers the controller's Functions. Modal includes their containing
package automatically, so their Images need no per-module source list.

Sandboxes get only the `sandbox/` subpackage, copied into the builder Image at
`/opt/runner/sandbox`. Its module entrypoints run with the agent or browser
dependencies on their Python path. They do not import the control plane.

## Setup

Requires Git, [uv](https://docs.astral.sh/uv/), a Modal workspace and an Anthropic API key with access to Opus 5.5. Modal compute and model calls incur charges.

Run from the repository root in Bash or Zsh. Skip `modal setup` if you're already authenticated.

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
export PATH="$PWD:$PATH"
modal setup
modal profile current
export MODAL_ENVIRONMENT=main
```

In your [Modal environment](https://modal.com/docs/guide/environments), create a [Secret](https://modal.com/docs/guide/secrets) named `airbnb-devai-anthropic` with the key `ANTHROPIC_API_KEY`, and the [GitHub Secret](#github-publishing). Use a separate environment if `airbnb-devai-poc` is already deployed there.

```bash
python -m devai_app.runtimes
modal deploy -m devai_app.app
devai build
```

In a new shell, repeat the activation and both exports from the repository root.

## Use Claude Code

Launch Claude Code from this checkout. Type [`/devai`](.claude/skills/devai/SKILL.md) to have Claude ask for the tasks, or paste a complete request like this one.

```text
/devai Run these three visx tasks in parallel.
1. In the gallery, show the filtered result count and add a "Clear filter" button.
2. In the bar chart, center F through Z below their bars without overlap on mobile.
3. Underline the active navigation link and set aria-current="page" on it alone.

Show me the diffs and screenshots for each task. Don't open PRs.
```

DevAI doesn't fetch tickets by ID. Paste the descriptions unless Claude already has them in the conversation or can read them through a connected tracker.

## Run a ticket

```bash
devai start "Change the heading above the homepage benefits list to 'Why visx?'"
```

Copy the returned session ID into `sid`.

```bash
sid="<sid from start>"
devai status "$sid"
```

The ticket [runs in the background](https://modal.com/docs/guide/function-invocation-methods). A session has one of four statuses.

| Status | Meaning | Next |
| --- | --- | --- |
| `running` | A turn is in progress. | Wait. |
| `ready` | The checks passed and the change is on its branch. | Review, then `steer` or `pr`. |
| `failed` | The turn did not pass. `error` says why. | `steer`, or start a new ticket. |
| `completed` | `devai pr` opened the PR. | Nothing. |

Once the status is `ready`, the whole change is one commit on the branch `devai/<sid>` in your private copy. `status` shows the browser checks, the branch and `compare`, a link to its diff on GitHub. To try it locally, fetch the branch in a clone of the private copy.

```bash
git fetch origin "devai/$sid" && git switch "devai/$sid"
```

Desktop and mobile screenshots appear in the PR. To send a follow-up instruction, reuse the session ID.

```bash
devai steer "$sid" "Make the heading 'Why choose visx?'"
devai status "$sid"
```

Repeat the review after each follow-up. A follow-up replaces the branch's commit, so fetch again and reset a local copy to it. The session's Sandbox shuts down after 10 idle minutes. A later `devai steer` boots the same Agent Image in a new Sandbox and restores the last `ready` turn from the [Volume](https://modal.com/docs/guide/volumes): the change and Claude's conversation. A session can be steered for 7 days after its last use.

### Open a private PR

When the session is `ready`, one command opens the PR for `devai/<sid>` with the checks and two screenshots.

```bash
devai pr "$sid" --summary "Rename the benefits heading"
```

The session becomes `completed`. It accepts no more follow-ups, so steer first and open the PR last.

## Run three tickets in parallel

**`python -m devai_app.demo` opens up to three private PRs.**

```bash
python -m devai_app.demo
```

The demo starts the gallery, bar chart and navigation tickets in parallel, waits for each to be `ready` and runs `devai pr`. It prints each session ID, Sandbox ID and the Modal components involved as it goes.

## GitHub publishing

The deployment needs this Secret. Every ready turn pushes a branch, and `devai pr` opens the PR.

1. [Copy visx](https://docs.github.com/en/repositories/creating-and-managing-repositories/duplicating-a-repository) into a private repository. Disable Actions before the first push. Keep its `master` branch in sync with upstream so it contains the commit each ticket starts from.
2. Create a [fine-grained personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token) limited to that repository, with **Contents** and **Pull requests** read/write access.
3. Create a Modal Secret named `airbnb-devai-github` with the keys `GITHUB_TOKEN` and `GITHUB_REPO` (for example `your-account/visx-private`).

The controller's `agent_turn` and `pr` Functions receive the Secret. No Sandbox does. The controller builds the commit through the GitHub API from the files staged in the Sandbox, so Git and repository scripts never run with credentials. It refuses any target under `airbnb/`.

Browser checks run in the agent's Sandbox. Run independent CI before merging.

## Session and deployment commands

| Command | Effect |
| --- | --- |
| `devai stop "$sid"` | Terminate the session's Sandbox now instead of waiting for the idle shutdown. A turn in progress ends as `failed`. `devai steer` still restores the last `ready` turn. |
| `devai build` | Refresh the prepared checkout on demand. A [scheduled run](https://modal.com/docs/guide/cron) of the same Function refreshes it once an hour, so a new ticket starts from a checkout at most an hour old. It takes a new Agent Image when upstream or the builder Image changed, and each is kept for 30 days. |
| `modal deploy -m devai_app.app` | [Redeploy](https://modal.com/docs/cli/latest/deploy) after changing controller, sandboxes, state or app code in `devai_app/`. |
| `python -m devai_app.runtimes && devai build` | Rebuild after changing `devai_app/sandbox/` or the [builder Image](devai_app/runtimes.py). Changes to the supported views in `devai_app/sandbox/visx_checks.py` also require a controller redeploy. Start a new ticket to use the rebuilt runtime. |

## Access and storage

- **Network.** Only the build Sandbox can reach GitHub and the Yarn package registry. A ticket Sandbox can reach only `api.anthropic.com`, from creation. [Secret injection (Beta)](https://modal.com/docs/guide/outbound-policies) adds the API key outside the Sandbox. Any process inside can use that route.
- **State.** The [Dict](https://modal.com/docs/sdk/py/latest/Dict) tracks sessions and the Agent Image. The CLI reads and writes session records there directly. Entries expire after seven inactive days. Each Sandbox mounts only its own session's folder of a [Volume](https://modal.com/docs/guide/volumes). It writes its screenshots there, and after each ready turn the change and Claude's transcript, so a later follow-up can restore them. The `pr` Function reads them through a read-only mount. The code itself is stored only on the GitHub branch. The Sandbox has no access to the GitHub token.

## Local verification

```bash
uv pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
ruff format --check .
```

These tests mock cloud operations. Browser tests use installed Playwright Chromium or, on macOS, Chrome in a separate temporary profile. If neither is available, those tests skip; install a test browser with `python -m playwright install chromium` to run them. `python -m devai_app.demo` is the paid end-to-end check.
