import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("entrypoint", ["app.start_session", "app.GitHub.pr"])
def test_module_entrypoint_registers_controller_and_publisher(entrypoint):
    result = subprocess.run(
        [sys.executable, "-m", "modal", "run", "-m", f"devai_app.app::{entrypoint}", "--help"],
        cwd=PROJECT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Options:" in result.stdout


def test_copied_sandbox_package_does_not_import_controller(tmp_path):
    shutil.copytree(
        PROJECT / "devai_app" / "sandbox",
        tmp_path / "sandbox",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from sandbox.capture import capture
from sandbox.visx_checks import VIEWS
assert callable(capture) and 'gallery' in VIEWS
assert 'modal' not in sys.modules
assert 'devai_app' not in sys.modules
""",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
