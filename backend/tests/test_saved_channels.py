"""Instances added to a running cluster survive a container restart (docker/cluster/entrypoint.sh)."""
import pathlib
import re
import subprocess

import pytest

SCRIPT = (pathlib.Path(__file__).resolve().parents[2] / "docker" / "cluster" / "entrypoint.sh").read_text()
BLOCK = re.search(r'^CHANNELS="\$\{SF_CHROME_CHANNELS.*?^fi\n', SCRIPT, re.S | re.M)[0]


@pytest.mark.parametrize("env, saved, want", [
    ("gemini,qwen", None, "gemini qwen|2"),
    ("gemini,qwen", "gemini,qwen,chatgpt,venice\n", "gemini qwen chatgpt venice|4"),
    ("gemini,qwen,deepseek", "gemini,qwen", "gemini qwen deepseek|2"),      # the longer list is the newer one
    ("gemini,qwen", "", "gemini qwen|2"),
])
def test_the_longer_list_wins(tmp_path, env, saved, want):
    file = tmp_path / "chrome_channels"
    if saved is not None:
        file.write_text(saved)
    out = subprocess.run(["bash", "-c", "set -euo pipefail\n" + BLOCK + 'echo "=$(echo $CHANNELS)|$SF_MAX_INSTANCES"'],
                         env={"PATH": "/usr/bin:/bin", "SF_CHROME_CHANNELS": env, "SF_MAX_INSTANCES": "2",
                              "SF_CHROME_CHANNELS_FILE": str(file)}, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "=" + want
