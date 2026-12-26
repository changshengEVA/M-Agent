"""Pytest wrapper running the JS trace-mirror parity test when Node.js is available."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_js_trace_mirror_parity() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    fixture = ROOT / "tests" / "fixtures" / "mirror_fixture.json"
    if not fixture.is_file():
        pytest.skip("mirror_fixture.json not generated")
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "js" / "test_mirror.js")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "MIRROR PARITY PASS" in proc.stdout


def test_js_track_model() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, str(ROOT / "tests" / "js" / "test_track_model.js")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "TRACK MODEL TEST PASS" in proc.stdout
