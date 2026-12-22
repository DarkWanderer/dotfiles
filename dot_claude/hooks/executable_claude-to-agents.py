#!/usr/bin/env python3
"""PostToolUse hook: enforce that AGENTS.md is the only agent-docs file.

Claude Code reads AGENTS.md natively, so CLAUDE.md is redundant. When either
file is written outside ~/.claude:
- CLAUDE.md that is only the legacy "@AGENTS.md" placeholder (or a symlink to
  AGENTS.md) is deleted.
- CLAUDE.md with real content is moved to AGENTS.md.
- If AGENTS.md already exists with other content, exit 2 so Claude merges by
  hand instead of this hook clobbering either file.
Claude is told about every change the hook makes, so it doesn't keep editing a
file that no longer exists.

~/.claude is exempt: user-level memory must stay ~/.claude/CLAUDE.md, as must
its chezmoi source (dot_claude/CLAUDE.md).
"""

import json
import os
import sys
from pathlib import Path

LEGACY_STUB = "@AGENTS.md"
CANONICAL = (
    "AGENTS.md is the canonical agent-docs file (Claude Code reads it "
    "natively): edit it instead and do not recreate CLAUDE.md."
)


def is_exempt(directory):
    # User-level memory is only read from ~/.claude/CLAUDE.md
    if directory.resolve() == (Path.home() / ".claude").resolve():
        return True
    # chezmoi source for ~/.claude, which deploys to the exempt directory
    return directory.name == "dot_claude"


def notify(message):
    # additionalContext reaches Claude without flagging the tool call as failed
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": message,
                }
            }
        )
    )
    return 0


def fail(message):
    print(message, file=sys.stderr)
    return 2


def main():
    data = json.load(sys.stdin)
    file_path = (data.get("tool_input") or {}).get("file_path")
    if not file_path:
        return 0

    edited = Path(file_path)
    if edited.name not in ("CLAUDE.md", "AGENTS.md") or is_exempt(edited.parent):
        return 0

    claude_md = edited.with_name("CLAUDE.md")
    agents_md = edited.with_name("AGENTS.md")

    if claude_md.is_symlink():
        if claude_md.resolve() == agents_md.resolve():
            claude_md.unlink()
            return notify(
                f"Deleted {claude_md}: it was a symlink to {agents_md}. {CANONICAL}"
            )
        # Moving or deleting would act on a file outside this directory
        return fail(
            f"ERROR: {claude_md} is a symlink to {claude_md.resolve()}. Move "
            f"the content into {agents_md} and remove {claude_md} manually. "
            f"{CANONICAL}"
        )

    if not claude_md.is_file():
        return 0

    content = claude_md.read_text()
    if content.strip() == LEGACY_STUB:
        claude_md.unlink()
        return notify(
            f"Deleted {claude_md}: it only contained the legacy "
            f"'{LEGACY_STUB}' placeholder. {CANONICAL}"
        )

    # A reverse compat link (AGENTS.md -> CLAUDE.md) holds no content of its
    # own, so it is replaced rather than compared, which would delete the only copy
    links_back = agents_md.is_symlink() and agents_md.resolve() == claude_md.resolve()
    if not links_back and os.path.lexists(agents_md):
        if agents_md.is_file() and agents_md.read_text().strip() == content.strip():
            claude_md.unlink()
            return notify(
                f"Deleted {claude_md}: it duplicated {agents_md}. {CANONICAL}"
            )
        return fail(
            f"ERROR: {claude_md} was NOT moved because {agents_md} already "
            f"exists with different content. Merge the CLAUDE.md content into "
            f"{agents_md}, then delete {claude_md}. {CANONICAL}"
        )

    claude_md.replace(agents_md)
    return notify(f"Moved {claude_md} to {agents_md}. {CANONICAL}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
