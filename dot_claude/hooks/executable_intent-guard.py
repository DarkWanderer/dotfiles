#!/usr/bin/env python3
"""PreToolUse hook: remind agents not to modify docs/intent/.

docs/intent/ holds human-written intent (see the `docs` skill). The file tools
(Edit, Write, MultiEdit, NotebookEdit) and Codex apply_patch are checked by
path: a path is under docs/intent when, resolved against the session
directory and with symlinks followed, its components contain `docs` followed by
`intent`. A match exits 2 with the reminder on stderr, which the agent sees.
Everything else exits 0, and so does any error.

Bash is not checked, by design. This is a reminder for cooperative agents, not
a security boundary; the `docs` skill and CLAUDE.md carry the rule.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

REASON = (
    "docs/intent holds human-written intent; agents must not modify it. "
    "Ask the user to make the change."
)
# A matcher broader than the one in settings.json must not block reading it
READ_TOOLS = frozenset({"Read", "Grep", "Glob", "LS", "NotebookRead"})
PATCH_PATH = re.compile(
    r"^[ \t]*\*\*\*[ \t]+(?:Add File|Update File|Delete File|Move to):[ \t]*(.+?)\s*$",
    re.MULTILINE,
)


def has_intent_components(path):
    parts = [p.casefold() for p in Path(path).parts]
    return any(a == "docs" and b == "intent" for a, b in zip(parts, parts[1:]))


def under_intent(path, cwd):
    candidate = Path(cwd) / path
    # Both spellings: a symlink into docs/intent and a path written under it
    # that leads elsewhere are each caught
    forms = [os.path.normpath(candidate)]
    try:
        forms.append(candidate.resolve())
    except (OSError, RuntimeError):
        # A symlink loop: the lexical form above is all there is
        pass
    return any(has_intent_components(f) for f in forms)


def violation(data):
    """The first path the tool call would modify under docs/intent, or None."""
    tool_input = data.get("tool_input")
    if data.get("tool_name") in READ_TOOLS or not isinstance(tool_input, dict):
        return None
    cwd = data.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    paths = [tool_input.get("file_path"), tool_input.get("notebook_path")]
    command = tool_input.get("command")
    if data.get("tool_name") == "apply_patch" and isinstance(command, str):
        paths += PATCH_PATH.findall(command)
    return next((p for p in paths if isinstance(p, str) and under_intent(p, cwd)), None)


def main():
    data = json.load(sys.stdin)
    target = violation(data) if isinstance(data, dict) else None
    if target is None:
        return 0
    print(f"Blocked: {target} would modify docs/intent. {REASON}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
