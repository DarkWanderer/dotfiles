#!/usr/bin/env python3
"""PostToolUse hook: auto-format files after file-edit tool calls.

Serves both agents: Claude Code's Edit|Write (payload carries file_path) and
Codex's apply_patch (payload carries the raw patch text, so paths are parsed
out of it).

Runs the matching formatter only if its binary is installed; skips silently
otherwise. A hook must never fail the tool call, so all errors are swallowed.
"""

import json
import os
import re
import shutil
import subprocess
import sys

FORMATTERS = {
    # "rs" is handled separately by format_rust(): cargo fmt first, so the
    # project's own edition is used, then a plain rustfmt fallback.
    "go": ["goimports", "-format-only", "-w"],
    "libsonnet": ["jsonnetfmt", "--in-place"],
    "jsonnet": ["jsonnetfmt", "--in-place"],
    "cs": ["csharpier"],
    "py": ["black"],
    "js": ["prettier", "--write"],
    "ts": ["prettier", "--write"],
    "tsx": ["prettier", "--write"],
    "jsx": ["prettier", "--write"],
    "json": ["prettier", "--write"],
    "yaml": ["prettier", "--write"],
    "yml": ["prettier", "--write"],
    "html": ["prettier", "--write"],
    "css": ["prettier", "--write"],
    "sh": ["shfmt", "-w"],
    "bash": ["shfmt", "-w"],
    "lua": ["stylua"],
    "nix": ["nixpkgs-fmt"],
    "zig": ["zig", "fmt"],
}

# Codex apply_patch has no file_path field. "Move to" is included because the
# source of a rename no longer exists, so the destination is what to format.
PATCH_PATH_RE = re.compile(
    r"^\*\*\* (?:Add File|Update File|Move to): (.+?)\s*$", re.MULTILINE
)


def format_rust(file_path):
    # cargo fmt resolves the project's own edition (including workspace
    # inheritance) via Cargo.toml; run from the file's directory so cargo's
    # upward manifest search starts in the right place. Falls back to plain
    # rustfmt when there's no Cargo.toml (standalone file) or cargo fails.
    # Run the path which() found: Windows only searches PATH for a bare name
    # with .exe, so a .cmd shim such as npm's would fail to start.
    cargo = shutil.which("cargo")
    if cargo:
        result = subprocess.run(
            [cargo, "fmt", "--", file_path],
            cwd=os.path.dirname(file_path),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
        if result.returncode == 0:
            return

    rustfmt = shutil.which("rustfmt")
    if rustfmt:
        subprocess.run(
            [rustfmt, "--edition", "2024", file_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )


def format_file(file_path):
    ext = file_path.rsplit(".", 1)[-1] if "." in os.path.basename(file_path) else ""
    if ext == "rs":
        format_rust(file_path)
        return

    cmd = FORMATTERS.get(ext)
    binary = shutil.which(cmd[0]) if cmd else None
    if not binary:
        return

    subprocess.run(
        [binary, *cmd[1:], file_path],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=15,
    )


def target_paths(data):
    tool_input = data.get("tool_input") or {}
    file_path = tool_input.get("file_path")
    if file_path:
        return [file_path]

    command = tool_input.get("command")
    if not isinstance(command, str):
        return []

    # Patch paths may be relative to the session cwd, which is not necessarily
    # this process's cwd. dict.fromkeys dedupes while keeping patch order.
    cwd = data.get("cwd") or os.getcwd()
    return list(
        dict.fromkeys(
            os.path.join(cwd, path) for path in PATCH_PATH_RE.findall(command)
        )
    )


def main():
    data = json.load(sys.stdin)
    for file_path in target_paths(data):
        if not os.path.isfile(file_path):
            continue
        # Per-file isolation: one formatter timing out must not skip the rest
        # of a multi-file patch.
        try:
            format_file(file_path)
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
