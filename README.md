# DevAI

Run background coding tasks on [visx](https://github.com/airbnb/visx) from your terminal. Each ticket gets a [Modal Sandbox](https://modal.com/docs/guide/sandboxes) with Claude, the dev server and Playwright. Preview changes, request revisions, then apply the patch locally or push it as a private PR with one command.

![Inside Modal, a Build Sandbox pulls airbnb/visx and snapshots a Base Image before each ticket and once a day. The DevAI CLI calls Controller Functions, which drive one Ticket Sandbox per ticket. That Sandbox can reach only the Anthropic API, with the key injected by Modal, and saves to a Checkpoint Image. The Controller keeps sessions in a Dict and files and screenshots in a Volume. A Publisher holding the GitHub token reads them and opens a branch and PR in the private copy. A browser previews the Sandbox directly.](docs/architecture.png)

[Editable Excalidraw diagram](docs/architecture.excalidraw) · [Controller](devai_app/controller.py) · [Agent](devai_app/sandbox/agent.py) · [Demo checks](devai_app/sandbox/visx_checks.py) · [GitHub publisher](devai_app/github.py)

## Project layout

```text
devai                      # Small CLI launcher
devai_app/
  __init__.py              # Register controller Functions and the GitHub class
  app.py                   # Shared Modal app, Dict, Volume and session helpers
  controller.py            # Ticket workflow and remote commands
  sandboxes.py             # Sandbox preparation and restoration
  state.py                 # Session and result records
  github.py                # Isolated publisher
  cli.py                   # Local command implementations
  demo.py                  # Three-ticket demo
  runtimes.py              # Build and publish the sandbox runtime
  sandbox/
    __init__.py            # Standalone package, no controller imports
    agent.py               # Claude runner
    visx_checks.py         # Browser capture and demo-specific checks
```

Following [Modal's project-structure guide](https://modal.com/docs/guide/project-structure),
application modules use relative imports and deploy with module mode. The package
initializer registers both modules that define remote Functions/classes. Modal
includes their containing package automatically, so the controller and publisher
Images need no per-module source list.

Sandboxes get only the `sandbox/` subpackage, copied into their runtime at
`/opt/runner/sandbox`. Its module entrypoints run with the agent or browser
dependencies on their Python path. They do not import the control plane.

## Setup

Requires Git, [uv](https://docs.astral.sh/uv/), a Modal workspace and an Anthropic API key with access to Opus 5.5. Modal compute and model calls incur charges. GitHub publishing is optional.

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

In your [Modal environment](https://modal.com/docs/guide/environments), create a [Secret](https://modal.com/docs/guide/secrets) named `airbnb-devai-anthropic` with the key `ANTHROPIC_API_KEY`. Use a separate environment if `airbnb-devai-poc` is already deployed there.

```bash
python -m devai_app.runtimes
modal deploy --strategy recreate -m devai_app.app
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
| `ready` | The checks passed and the patch is not empty. | Review, then `revise`, `pull` or `pr`. |
| `failed` | The turn did not pass. `error` says why. | `revise` or `stop`. |
| `completed` | `devai pr` pushed the branch and opened the PR. | `stop`. |

Once the status is `ready`, inspect the change.

```bash
devai diff "$sid"
devai preview "$sid"
```

`status` shows the browser checks, `diff` the patch and `preview` the running app. Before and after screenshots appear in the PR. To request a revision, reuse the session ID.

```bash
devai revise "$sid" "Make the heading 'Why choose visx?'"
devai status "$sid"
```

Repeat the review after each revision. Nothing leaves Modal until you run `devai pull` or `devai pr`. Keep the [preview URL](https://modal.com/docs/guide/sandbox-networking) private.

### Apply the patch locally

Use a clean visx checkout at the `head` SHA from `devai status`. To clone one, start outside this repo. A successful `devai pull` applies the patch and closes the session.

```bash
git clone https://github.com/airbnb/visx.git
cd visx
git switch -c "devai/$sid" "<head from status>"
devai pull "$sid"
git status --short
git diff
```

### Open a private PR

This needs the [GitHub setup](#optional-github-publishing) below. When the session is `ready`, one command pushes the change as a single commit on `devai/<sid>` and opens the PR with the checks and four screenshots.

```bash
devai pr "$sid" --summary "Rename the benefits heading"
devai stop "$sid"
```

The session becomes `completed`. It accepts no more revisions, so revise first and open the PR last.

## Run three tickets in parallel

**`python -m devai_app.demo` opens up to three private PRs.** It requires the [GitHub setup](#optional-github-publishing) and a current `devai login`.

```bash
python -m devai_app.demo
```

The demo refreshes the prepared checkout, starts the gallery, bar chart and navigation tickets in parallel, waits for each to be `ready` and runs `devai pr`. It prints each session ID, Sandbox ID and the Modal components involved as it goes.

## Optional GitHub publishing

Without this setup, tickets still run and `devai pull` takes the patch. `devai pr` reports that GitHub is not configured.

Use one trusted developer per deployment. Anyone who can invoke the publisher can use its active login.

1. [Copy visx](https://docs.github.com/en/repositories/creating-and-managing-repositories/duplicating-a-repository) into a private repository. Disable Actions before the first push. Keep its `master` branch in sync with upstream so it contains the commit each ticket starts from.
2. [Register a private GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) with Device Flow enabled and webhooks disabled. Grant **Contents** and **Pull requests** read/write access. Install it only on the private copy.
3. Export these identifiers before each deployment. Sign in with push access.

```bash
export DEVAI_GITHUB_CLIENT_ID="<GitHub App client ID>"
export DEVAI_GITHUB_REPO="your-account/visx-private"
modal deploy --strategy recreate -m devai_app.app
devai login
```

The token stays in the publisher's memory. The Sandbox never receives it. The publisher builds the commit through the GitHub API from files the controller saved, so it never runs Git or repository scripts with credentials. It refuses any target under `airbnb/`.

If the publisher loses its login, run `devai login` again. Browser checks run in the agent's Sandbox. Run independent CI before merging.

## Session and deployment commands

| Command | Effect |
| --- | --- |
| `devai sleep "$sid"` | Release the Sandbox. The next preview or revision restores the [filesystem checkpoint](https://modal.com/docs/guide/sandbox-snapshots) and Claude history. |
| `devai stop "$sid"` | Close the session and delete its Sandbox, latest checkpoint and review files. A pushed branch and its PR remain. |
| `devai build` | Refresh the prepared checkout on demand. Each new ticket also refreshes it before starting. A [scheduled run](https://modal.com/docs/guide/cron) of the same Function renews it once a day. |
| `modal deploy --strategy recreate -m devai_app.app` | [Redeploy](https://modal.com/docs/cli/latest/deploy) after changing controller, sandboxes, state, app or publisher code in `devai_app/`. |
| `python -m devai_app.runtimes && devai build` | Rebuild after changing `devai_app/sandbox/` or the [runtime Image](devai_app/runtimes.py). Changes to the supported views in `devai_app/sandbox/visx_checks.py` also require a controller redeploy. Start a new ticket to use the rebuilt runtime. |

## Access and storage

- **Network.** Only the build Sandbox can reach GitHub and package registries. A ticket Sandbox can reach only `api.anthropic.com`, from creation. [Secret injection (Beta)](https://modal.com/docs/guide/outbound-policies) adds the API key outside the Sandbox. Any process inside can use that route.
- **State.** The [Dict](https://modal.com/docs/sdk/py/latest/Dict) tracks sessions and Image IDs. Entries expire after seven inactive days. The controller saves patches, browser results and screenshots to a [Volume](https://modal.com/docs/guide/volumes) the publisher reads. The Sandbox has no access to that Volume or the GitHub token.

## Local verification

```bash
uv pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
ruff format --check .
```

These tests mock cloud operations. Browser tests use installed Playwright Chromium or, on macOS, Chrome in a separate temporary profile. If neither is available, those tests skip; install a test browser with `python -m playwright install chromium` to run them. `python -m devai_app.demo` is the paid end-to-end check.
