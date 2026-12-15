"""Safety checks for the shell-based local demo journey."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_smoke.sh"


@pytest.mark.parametrize("url", [
    "https://remote.example.test", "http://127.0.0.1.example.test",
    "http://user:secret@127.0.0.1", "http://127.0.0.1/?token=x",
    "http://127.0.0.1:0", "http://127.0.0.1/path", "http://127.0.0.1/#fragment",
])
def test_demo_rejects_remote_or_ambiguous_origin_before_network(url):
    result = subprocess.run(
        ["bash", str(SCRIPT)], env={**os.environ, "FLOWOPS_DEMO_URL": url, "PYTHONOPTIMIZE": "1"},
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 2
    assert "loopback origin" in result.stderr and "Checking" not in result.stdout


def test_guided_demo_requires_disposable_opt_in_before_network():
    result = subprocess.run(
        ["bash", str(SCRIPT), "--journey"],
        env={**os.environ, "FLOWOPS_DEMO_URL": "http://127.0.0.1:8000", "FLOWOPS_DISPOSABLE_DEMO": "0"},
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 2
    assert "FLOWOPS_DISPOSABLE_DEMO=1" in result.stderr and "Checking" not in result.stdout
