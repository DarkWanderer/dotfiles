#!/usr/bin/env python3
"""Tests for the claude-to-agents.py PostToolUse hook."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = Path(__file__).parent.parent / "dot_claude/hooks/executable_claude-to-agents.py"


def run_hook(file_path: Path, home: Path | None = None) -> tuple[int, str, str]:
    payload = json.dumps({"tool_input": {"file_path": str(file_path)}})
    # Path.home() reads USERPROFILE on Windows and HOME elsewhere.
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home)) if home else None
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


def test_claude_only_moved_to_agents():
    """CLAUDE.md=X, no AGENTS.md → CLAUDE.md moved to AGENTS.md, Claude notified."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        content = "# Docs\nSome content\n"
        claude_md.write_text(content)

        rc, stdout, _ = run_hook(claude_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert agents_md.read_text() == content
        assert not claude_md.exists()
        context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        assert "Moved" in context and "AGENTS.md" in context


def test_stub_deleted():
    """CLAUDE.md=@AGENTS.md, AGENTS.md=X → CLAUDE.md deleted, AGENTS.md untouched."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        claude_md.write_text("@AGENTS.md\n")
        agents_md.write_text("# Canonical docs\n")

        rc, stdout, _ = run_hook(agents_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert not claude_md.exists()
        assert agents_md.read_text() == "# Canonical docs\n"
        assert (
            "Deleted" in json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
        )


def test_stub_deleted_without_agents():
    """CLAUDE.md=@AGENTS.md, no AGENTS.md → stub is not moved into AGENTS.md."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        claude_md.write_text("@AGENTS.md\n")

        rc, _, _ = run_hook(claude_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert not claude_md.exists()
        assert not (d / "AGENTS.md").exists()


def test_duplicate_deleted():
    """CLAUDE.md=AGENTS.md=X → CLAUDE.md deleted, AGENTS.md=X."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        content = "# Shared content\n"
        claude_md.write_text(content)
        agents_md.write_text(content)

        rc, _, _ = run_hook(agents_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert agents_md.read_text() == content
        assert not claude_md.exists()


def test_differ_exits_2():
    """CLAUDE.md=X, AGENTS.md=Y → both unchanged, exit 2 with a warning."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        claude_md.write_text("Content X\n")
        agents_md.write_text("Content Y\n")

        rc, _, stderr = run_hook(claude_md)

        assert rc == 2, f"expected exit 2, got {rc}"
        assert claude_md.read_text() == "Content X\n"
        assert agents_md.read_text() == "Content Y\n"
        assert "NOT moved" in stderr


def test_agents_only_untouched():
    """AGENTS.md=X, no CLAUDE.md → nothing created, no output."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        agents_md = d / "AGENTS.md"
        agents_md.write_text("# Solo docs\n")

        rc, stdout, _ = run_hook(agents_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert not (d / "CLAUDE.md").exists()
        assert agents_md.read_text() == "# Solo docs\n"
        assert stdout == ""


def test_claude_symlinked_to_agents_removed():
    """CLAUDE.md is a symlink to AGENTS.md → link removed, AGENTS.md content kept."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        content = "# Real docs\nSome content\n"
        agents_md.write_text(content)
        claude_md.symlink_to(agents_md)

        rc, _, _ = run_hook(agents_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert agents_md.read_text() == content
        assert not claude_md.is_symlink() and not claude_md.exists()


def test_claude_symlinked_elsewhere_not_clobbered():
    """CLAUDE.md is a symlink to an unrelated file → nothing touched, exit 2."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        other = d / "other.md"
        other_content = "Unrelated real content\n"
        other.write_text(other_content)
        claude_md.symlink_to(other)

        rc, _, stderr = run_hook(claude_md)

        assert rc == 2, f"expected exit 2, got {rc}"
        assert other.read_text() == other_content, (
            "symlink target must not be clobbered"
        )
        assert claude_md.is_symlink()
        assert not (d / "AGENTS.md").exists()
        assert "manually" in stderr.lower()


def test_agents_symlinked_to_claude_migrated():
    """AGENTS.md is a symlink to CLAUDE.md → link replaced by the real content,
    CLAUDE.md gone; the duplicate check must not delete the only copy."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        claude_md = d / "CLAUDE.md"
        agents_md = d / "AGENTS.md"
        content = "# Real docs\n"
        claude_md.write_text(content)
        agents_md.symlink_to("CLAUDE.md")

        rc, _, _ = run_hook(claude_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert not agents_md.is_symlink()
        assert agents_md.read_text() == content
        assert not claude_md.exists()


def test_home_claude_dir_exempt():
    """~/.claude/CLAUDE.md is user-level memory and must stay in place."""
    with tempfile.TemporaryDirectory() as home:
        claude_dir = Path(home) / ".claude"
        claude_dir.mkdir()
        claude_md = claude_dir / "CLAUDE.md"
        claude_md.write_text("# User memory\n")

        rc, stdout, _ = run_hook(claude_md, home=Path(home))

        assert rc == 0, f"expected exit 0, got {rc}"
        assert claude_md.read_text() == "# User memory\n"
        assert not (claude_dir / "AGENTS.md").exists()
        assert stdout == ""


def test_chezmoi_source_dir_exempt():
    """dot_claude/CLAUDE.md is the chezmoi source of ~/.claude/CLAUDE.md."""
    with tempfile.TemporaryDirectory() as d:
        source_dir = Path(d) / "dot_claude"
        source_dir.mkdir()
        claude_md = source_dir / "CLAUDE.md"
        claude_md.write_text("# User memory\n")

        rc, _, _ = run_hook(claude_md)

        assert rc == 0, f"expected exit 0, got {rc}"
        assert claude_md.read_text() == "# User memory\n"
        assert not (source_dir / "AGENTS.md").exists()


if __name__ == "__main__":
    tests = [
        test_claude_only_moved_to_agents,
        test_stub_deleted,
        test_stub_deleted_without_agents,
        test_duplicate_deleted,
        test_differ_exits_2,
        test_agents_only_untouched,
        test_claude_symlinked_to_agents_removed,
        test_claude_symlinked_elsewhere_not_clobbered,
        test_agents_symlinked_to_claude_migrated,
        test_home_claude_dir_exempt,
        test_chezmoi_source_dir_exempt,
    ]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            print(f"FAIL {t.__name__}: {e}")
            failures += 1
        except Exception as e:
            print(f"ERROR {t.__name__}: {e}")
            failures += 1
    sys.exit(failures)
