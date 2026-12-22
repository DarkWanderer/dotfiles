#!/usr/bin/env python3
"""Tests for the sort-settings.py SessionEnd hook."""

import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).parent.parent / "dot_claude/hooks/executable_sort-settings.py"


def run_hook(path: Path) -> tuple[int, str, str]:
    result = subprocess.run(
        [sys.executable, str(HOOK), str(path)],
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def test_sorts_and_dedupes_case_insensitively(tmp_path):
    """Exact-duplicate entries collapse; remaining entries sort by casefold."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "permissions": {
            "allow": ["Bash(sort:*)", "Bash(cat:*)", "bash(apple:*)", "Bash(cat:*)"],
        }
    }))

    rc, _, _ = run_hook(path)

    assert rc == 0, f"expected exit 0, got {rc}"
    data = json.loads(path.read_text())
    assert data["permissions"]["allow"] == ["bash(apple:*)", "Bash(cat:*)", "Bash(sort:*)"]


def test_idempotent(tmp_path):
    """Running the hook twice produces byte-identical output."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "permissions": {"allow": ["Bash(b:*)", "Bash(a:*)"], "ask": ["Bash(c:*)"]},
        "model": "opusplan",
    }))

    rc1, _, _ = run_hook(path)
    once = path.read_text()
    rc2, _, _ = run_hook(path)
    twice = path.read_text()

    assert rc1 == 0 and rc2 == 0
    assert once == twice


def test_canonicalizes_key_order_and_indent(tmp_path):
    """Top-level keys get sorted and re-serialized with 2-space indent."""
    path = tmp_path / "settings.json"
    path.write_text('{"model":"opusplan","alwaysThinkingEnabled":true}')

    rc, _, _ = run_hook(path)

    assert rc == 0
    expected = json.dumps(
        {"alwaysThinkingEnabled": True, "model": "opusplan"},
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    ) + "\n"
    assert path.read_text() == expected


def test_invalid_json_left_untouched(tmp_path):
    """A partially-written / malformed file must not be clobbered."""
    path = tmp_path / "settings.json"
    original = "{not valid json"
    path.write_text(original)

    rc, _, _ = run_hook(path)

    assert rc == 0, f"expected exit 0, got {rc}"
    assert path.read_text() == original


def test_nonexistent_path_exits_zero(tmp_path):
    """A missing settings.json (e.g. first run) must not surface a hook error."""
    path = tmp_path / "does-not-exist.json"

    rc, _, stderr = run_hook(path)

    assert rc == 0, f"expected exit 0, got {rc}, stderr={stderr!r}"


if __name__ == "__main__":
    import tempfile

    tests = [
        test_sorts_and_dedupes_case_insensitively,
        test_idempotent,
        test_canonicalizes_key_order_and_indent,
        test_invalid_json_left_untouched,
        test_nonexistent_path_exits_zero,
    ]
    failures = 0
    for t in tests:
        with tempfile.TemporaryDirectory() as d:
            try:
                t(Path(d))
                print(f"PASS {t.__name__}")
            except AssertionError as e:
                print(f"FAIL {t.__name__}: {e}")
                failures += 1
            except Exception as e:
                print(f"ERROR {t.__name__}: {e}")
                failures += 1
    sys.exit(failures)
