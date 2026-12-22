#!/usr/bin/env python3
"""Tests that the PATH snippets in dot_bashrc.d stay idempotent.

`source ~/.bashrc` re-runs every snippet, so any unguarded prepend piles up
duplicate PATH entries. Snippets run in a real bash with a scrubbed
environment, so the host's own (possibly already polluted) PATH can't leak in.
"""

import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

BASHRC_D = Path(__file__).parent.parent / "dot_bashrc.d"
PATH_SNIPPETS = [BASHRC_D / "02-path", BASHRC_D / "04-cuda-path"]
CUDA_BIN = "/usr/local/cuda/bin"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash not installed"
)


def path_after_sourcing(initial_path: str, times: int) -> list[str]:
    # bash only warns when sourcing a missing file, which would make the
    # duplicate checks below pass vacuously.
    missing = [str(snippet) for snippet in PATH_SNIPPETS if not snippet.is_file()]
    assert not missing, f"missing snippets: {missing}"

    script = "\n".join(
        [f'. "{snippet}"' for snippet in PATH_SNIPPETS] * times + ['printf %s "$PATH"']
    )
    result = subprocess.run(
        [
            "env",
            "-i",
            "HOME=/home/test",
            f"PATH={initial_path}",
            "bash",
            "--norc",
            "-c",
            script,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"bash failed: {result.stderr}"
    return result.stdout.split(":")


@pytest.mark.parametrize("initial_path", ["/usr/bin:/bin", f"{CUDA_BIN}:/usr/bin:/bin"])
def test_repeated_sourcing_adds_no_duplicates(initial_path):
    entries = path_after_sourcing(initial_path, times=5)

    duplicates = {entry: n for entry, n in Counter(entries).items() if n > 1}
    assert not duplicates


def test_existing_cuda_entry_is_kept_exactly_once():
    entries = path_after_sourcing(f"/usr/bin:{CUDA_BIN}:/bin", times=3)

    assert entries.count(CUDA_BIN) == 1


def test_user_tool_dirs_are_added():
    entries = path_after_sourcing("/usr/bin:/bin", times=1)

    for suffix in (".cargo/bin", ".npm/bin", "bin", ".local/bin", "go/bin"):
        assert f"/home/test/{suffix}" in entries
