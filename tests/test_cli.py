import subprocess
import sys

import pytest


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_without_github_credentials(flag: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pr_conflict_bot", flag],
        env={},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "usage: pr-conflict-bot" in result.stdout
    assert "GITHUB_APP_ID" not in result.stderr
