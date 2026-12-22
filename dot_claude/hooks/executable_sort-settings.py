#!/usr/bin/env python3
"""Canonicalize a Claude Code settings file: sorted keys, 2-space indent.

Claude Code rewrites ~/.claude/settings.json with nondeterministic key order,
which causes phantom diffs in chezmoi. Keeping the deployed file and the
chezmoi source in the same canonical form keeps them byte-identical.
"""

import json
import sys
from pathlib import Path


def sort_permissions(data: dict) -> None:
    """Claude Code appends new permission entries at arbitrary positions;
    keep the lists sorted and deduplicated so they don't drift either."""
    permissions = data.get("permissions")
    if not isinstance(permissions, dict):
        return
    for key in ("allow", "ask", "deny"):
        entries = permissions.get(key)
        if isinstance(entries, list) and all(isinstance(e, str) for e in entries):
            permissions[key] = sorted(set(entries), key=lambda e: (e.casefold(), e))


def canonicalize(path: Path) -> None:
    original = path.read_text()
    try:
        data = json.loads(original)
    except json.JSONDecodeError:
        # Never clobber a file we can't parse (e.g. a partial concurrent write)
        return
    sort_permissions(data)
    canonical = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if canonical != original:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(canonical)
        tmp.replace(path)


if __name__ == "__main__":
    try:
        target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".claude" / "settings.json"
        canonicalize(target)
    except Exception:
        sys.exit(0)
