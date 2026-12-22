#!/usr/bin/env python3
"""Claude Code status line: model, output style, cwd, git branch,
context-window usage, 5h rate-limit window, session cost.

Reads the status line JSON from stdin and prints a single line. Schema:
https://code.claude.com/docs/en/statusline.md
"""

import json
import os
import subprocess
import sys
import time


def git_branch(cwd):
    """Current branch, or short commit hash when detached; '' if not a repo."""
    if not cwd:
        return ""
    for args in (["symbolic-ref", "--short", "HEAD"], ["rev-parse", "--short", "HEAD"]):
        try:
            out = subprocess.run(
                ["git", "-C", cwd, "--no-optional-locks", *args],
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return ""


def reset_eta(resets_at):
    """' (Hh Mm)' until the unix-epoch reset, or '' if missing/already past."""
    if resets_at is None:
        return ""
    delta = int(resets_at) - int(time.time())
    if delta <= 0:
        return ""
    return f" ({delta // 3600}h{delta % 3600 // 60}m)"


def build(data):
    """Assemble the ordered, non-empty status line segments."""

    def get(*path):
        cur = data
        for key in path:
            if not isinstance(cur, dict) or cur.get(key) is None:
                return None
            cur = cur[key]
        return cur

    parts = []

    # Each segment is wrapped on its own: one segment hitting an unexpected
    # shape must not blank segments that already rendered fine.

    try:
        # Model first — the clearest guard against an accidental expensive run.
        if model := get("model", "display_name"):
            # effort is absent for models without a reasoning-effort parameter.
            if effort := get("effort", "level"):
                model = f"{model} ({effort})"
            parts.append(model)
    except Exception:
        pass

    try:
        # Output style only when it's not the default.
        style = get("output_style", "name")
        if style and style != "default":
            parts.append(f"[{style}]")
    except Exception:
        pass

    # cwd is needed for the branch lookup below, but both are appended after
    # the other segments so the more volatile status info reads first.
    cwd = None
    try:
        cwd = get("workspace", "current_dir") or data.get("cwd")
    except Exception:
        pass

    try:
        # Context usage; used_percentage is null early on, so fall back to the
        # over-200k flag, which signals proximity to auto-compact.
        ctx = get("context_window", "used_percentage")
        if ctx is not None:
            parts.append(f"ctx {round(ctx)}%")
        elif data.get("exceeds_200k_tokens"):
            parts.append("ctx >200k")
    except Exception:
        pass

    try:
        # 5h rate-limit window: present only on Pro/Max after the first response,
        # absent on API billing. Shows remaining budget and time until reset.
        fh_used = get("rate_limits", "five_hour", "used_percentage")
        if fh_used is not None:
            eta = reset_eta(get("rate_limits", "five_hour", "resets_at"))
            parts.append(f"5h {round(100 - fh_used)}% left{eta}")
    except Exception:
        pass

    try:
        cost = get("cost", "total_cost_usd")
        if cost is not None and round(cost, 4) != 0:
            parts.append(f"${cost:.4f}")
    except Exception:
        pass

    try:
        # Working directory, home shortened to ~.
        if cwd:
            home = os.path.expanduser("~")
            # Prefix match alone would also shorten a sibling like
            # ~-projects when home is ~ — require the separator (or an
            # exact match) so only real descendants of home collapse.
            if cwd == home or cwd.startswith(home + os.sep):
                parts.append(f"~{cwd[len(home):]}")
            else:
                parts.append(cwd)
    except Exception:
        pass

    try:
        if branch := git_branch(cwd):
            parts.append(branch)
    except Exception:
        pass

    return parts


def main():
    parts = build(json.load(sys.stdin))
    print(" | ".join(parts))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # A status line must never break the prompt; stay silent on bad input.
        pass
