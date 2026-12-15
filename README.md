# DevAI

Run background coding tasks on [visx](https://github.com/airbnb/visx) from your terminal. Each ticket gets a [Modal Sandbox](https://modal.com/docs/guide/sandboxes) with Claude, the dev server and Playwright. Preview changes, request revisions and apply the patch locally or open a private PR.

![A scheduled build prepares a visx Image. Controller Functions start one Sandbox per ticket, checkpoint edits and save review files to a Volume. A separate publisher writes to GitHub.](docs/architecture.png)

[Code walkthrough](docs/walkthrough.md) · [Editable Excalidraw diagram](docs/architecture.excalidraw) · [Controller](controller.py) · [Agent](agent.py) · [Demo checks](visx_checks.py) · [GitHub publisher](github.py)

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
python runtimes.py
modal deploy controller.py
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

Show me the diffs and screenshots for each task. Keep all changes off GitHub.
```

DevAI doesn't fetch tickets by ID. Paste the descriptions unless Claude already has them in the conversation or can read them through a connected tracker.

## Run a ticket

```bash
devai start --no-publish "Change the heading above the homepage benefits list to 'Why visx?'"
```

Copy the returned session ID into `sid`.

```bash
sid="<sid from start>"
devai status "$sid"
```

The ticket [runs in the background](https://modal.com/docs/guide/function-invocation-methods). Once the status is `awaiting_review`, inspect the change.

```bash
devai diff "$sid"
devai preview "$sid"
devai artifacts "$sid"
```

Inspect the patch, checks and screenshots in `devai-review/`. To request a revision, reuse the session ID.

```bash
devai revise "$sid" "Make the heading 'Why choose visx?'"
devai status "$sid"
```

Repeat the review after each revision. If `passed` is false, inspect `error` and `checks` before retrying. Keep the [preview URL](https://modal.com/docs/guide/sandbox-networking) private.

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

## Run three tickets in parallel

Start the gallery, bar chart and navigation tasks without GitHub writes. Rerun `python demo.py review` to check the latest batch.

```bash
python demo.py --no-publish
python demo.py review
```

**Running `python demo.py` without arguments automatically publishes branches and opens up to three private PRs.** It requires [GitHub setup](#optional-github-publishing). Add `--verbose` for workspace IDs and progress details. Use `--stage` to require manual publishing instead.

## Optional GitHub publishing

Use one trusted developer per deployment. Anyone who can invoke the publisher can use its active login.

1. [Copy visx](https://docs.github.com/en/repositories/creating-and-managing-repositories/duplicating-a-repository) into a private repository. Disable Actions before the first push. Keep the default branch `master` at the same commit as upstream.
2. [Register a private GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) with Device Flow enabled and webhooks disabled. Grant **Contents** and **Pull requests** read/write access. Install it only on the private copy.
3. Export these identifiers before each deployment. Find the numeric repository ID with `gh api repos/OWNER/REPO --jq .id`. Sign in with push access.

```bash
export DEVAI_GITHUB_CLIENT_ID="<GitHub App client ID>"
export DEVAI_GITHUB_REPO="your-account/visx-private"
export DEVAI_GITHUB_REPO_ID="<numeric repository ID>"
export DEVAI_GITHUB_USER="your-account"
modal deploy controller.py
devai login
```

With publishing configured, passing turns push automatically. Use `--stage` to review before pushing or `--no-publish` to keep all changes off GitHub. Revisions inherit the session's publishing mode.

```bash
devai start --stage --check bars "Label each bar with its letter"
```

Use the returned session ID and wait for `awaiting_publish`.

```bash
sid="<sid from start>"
devai status "$sid"
```

Review the staged patch and screenshots.

```bash
devai diff "$sid"
devai artifacts "$sid"
```

When ready, push `devai/<sid>` to the private copy. The next `diff` fetches the published patch and records its SHA as reviewed.

```bash
devai publish "$sid"
devai diff "$sid"
```

After confirming the published diff, open the PR with screenshots and close the session.

```bash
devai pr "$sid"
devai stop "$sid"
devai logout
```

If the publisher loses its login, run `devai login` again. Browser checks run in the agent's workspace. Run independent CI before merging.

## Session and deployment commands

| Command | Effect |
| --- | --- |
| `devai sleep "$sid"` | Release the Sandbox. The next preview or revision restores the [filesystem checkpoint](https://modal.com/docs/guide/sandbox-snapshots) and Claude history. |
| `devai stop "$sid"` | Close the session and delete its latest checkpoint and review files. Published branches and PRs remain. |
| `devai build` | Refresh the prepared checkout on demand. A [scheduled build](https://modal.com/docs/guide/cron) checks every 30 minutes for 24 hours after the last ticket starts. |
| `modal deploy controller.py` | [Redeploy](https://modal.com/docs/cli/latest/deploy) after changing `controller.py`, `workspace.py`, `state.py`, `app.py` or `github.py`. |
| `python runtimes.py && devai build` | Rebuild after changing `agent.py`, `capture.py`, `visx_checks.py` or the [runtime Image](runtimes.py). Changes to the supported views in `visx_checks.py` also require a controller redeploy. Start a new ticket to use the rebuilt runtime. |

## Access and storage

- **Network.** Setup allows GitHub and package registries. During a turn, only `api.anthropic.com` is allowed. [Secret injection (Beta)](https://modal.com/docs/guide/outbound-policies) adds the API key outside the Sandbox. Any process inside can use that route.
- **State.** The [Dict](https://modal.com/docs/sdk/py/latest/Dict) tracks sessions and Image IDs. Entries expire after seven inactive days. The controller saves patches, browser results and screenshots to a [Volume](https://modal.com/docs/guide/volumes) the publisher reads. The Sandbox has no access to that Volume or the GitHub token.

## Local verification

```bash
uv pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
ruff format --check .
```

These tests mock cloud operations. Browser tests use installed Playwright Chromium or, on macOS, Chrome in a separate temporary profile. If neither is available, those tests skip; install a test browser with `python -m playwright install chromium` to run them. `smoke.py --live` remains the separate paid end-to-end check.
