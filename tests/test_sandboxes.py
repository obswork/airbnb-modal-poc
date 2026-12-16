from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from devai_app import sandboxes as ws


@pytest.fixture
def sandbox(monkeypatch):
    sb = Mock(object_id="sandbox")
    sb.snapshot_filesystem.return_value = SimpleNamespace(object_id="snapshot")
    monkeypatch.setattr(ws.modal.Image, "from_id", lambda image: image)
    monkeypatch.setattr(ws.modal.Sandbox, "create", Mock(return_value=sb))
    monkeypatch.setattr(ws, "shell", Mock(return_value="head"))
    monkeypatch.setattr(ws, "reviews", Mock())
    return sb


def test_ticket_sandbox_starts_restricted_and_never_runs_setup(sandbox, image="agent-image"):
    assert ws.start_sandbox("sid", "user", image) is sandbox
    ws.shell.assert_not_called()
    sandbox.set_outbound_policy.assert_not_called()
    kwargs = ws.modal.Sandbox.create.call_args.kwargs
    assert kwargs["image"] == image
    assert kwargs["outbound_policy"] is ws.INFERENCE
    # It mounts only its own session's folder of the Volume.
    ws.reviews.with_mount_options.assert_called_once_with(sub_path="/sid")
    assert kwargs["volumes"] == {"/reviews": ws.reviews.with_mount_options.return_value}


def test_build_sandbox_boots_the_builder_image_with_setup_access(sandbox):
    builder = SimpleNamespace(object_id="builder")
    agent_image = ws.snapshot_agent_image(builder)
    commands = [call.args[1] for call in ws.shell.call_args_list]
    assert commands[0].startswith("git clone") and "yarn install" in commands[1]
    kwargs = ws.modal.Sandbox.create.call_args.kwargs
    assert (kwargs["image"], kwargs["outbound_policy"]) == (builder, ws.SETUP)
    assert agent_image == {"head": "head", "builder_image": "builder", "image": "snapshot"}
    sandbox.terminate.assert_called_once()
