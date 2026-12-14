"""Shared Modal resources for DevAI."""

import modal

NAME = "airbnb-devai-poc"

controller_image = modal.Image.debian_slim().add_local_python_source("app")
app = modal.App(NAME, image=controller_image)

# Successive CLI calls can land in different containers. A named Dict gives all of them
# the same prepared checkout (base:visx) and developer sessions (session:<sid>).
db = modal.Dict.from_name(NAME, create_if_missing=True)


class DevAIError(RuntimeError):
    """A controller-authored message safe to show in status, without raw command output."""
