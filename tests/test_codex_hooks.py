#!/usr/bin/env python3
"""Consistency checks between the Codex hooks.json and the Claude settings.json
it mirrors, so a script rename can't update one agent or one platform only.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
CODEX_HOOKS = REPO_ROOT / "dot_codex/hooks.json"
CLAUDE_SETTINGS = REPO_ROOT / "dot_claude/settings.json"
HOOKS_SOURCE = REPO_ROOT / "dot_claude/hooks"
SCRIPT_BASENAME = "format-after-edit.py"
SCRIPT_SOURCE = HOOKS_SOURCE / f"executable_{SCRIPT_BASENAME}"
# Hooks that are meant to run under Codex as well; the rest are Claude-only
MIRRORED_SCRIPTS = {"format-after-edit.py", "docs-lint.py", "intent-guard.py"}


def format_hook(config: dict) -> dict:
    """Return the single command hook whose command runs the format script."""
    found = [
        hook
        for group in config["hooks"]["PostToolUse"]
        for hook in group["hooks"]
        if SCRIPT_BASENAME in hook["command"]
    ]
    assert len(found) == 1, f"expected exactly one {SCRIPT_BASENAME} hook, got {found}"
    return found[0]


def registrations(config: dict) -> dict:
    """(event, script basename) -> every (matcher, hook) that registers it.

    A script registered under two matchers keeps both entries, so the two
    agents are compared as a whole instead of by whichever entry came last.
    """
    found = {}
    for event, groups in config["hooks"].items():
        for group in groups:
            for hook in group["hooks"]:
                key = (event, hook["command"].rsplit("/", 1)[-1])
                found.setdefault(key, []).append((group.get("matcher"), hook))
    return found


def shape(entries: list) -> list:
    """What must be identical in both agents: matcher, command and type."""
    return sorted((m or "", h["command"], h["type"]) for m, h in entries)


def test_codex_command_matches_claude_command():
    codex = format_hook(json.loads(CODEX_HOOKS.read_text()))
    claude = format_hook(json.loads(CLAUDE_SETTINGS.read_text()))

    assert codex["command"] == claude["command"]


def test_codex_windows_command_references_same_script():
    codex = format_hook(json.loads(CODEX_HOOKS.read_text()))

    assert codex["commandWindows"].endswith(f'\\.claude\\hooks\\{SCRIPT_BASENAME}"')


def test_referenced_script_exists_in_source_tree():
    assert SCRIPT_SOURCE.is_file()


def test_codex_registers_exactly_the_mirrored_hooks():
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))

    assert {script for _, script in codex} == MIRRORED_SCRIPTS


def test_every_codex_hook_mirrors_the_claude_registration():
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))
    claude = registrations(json.loads(CLAUDE_SETTINGS.read_text()))

    for key, entries in codex.items():
        assert key in claude, f"{key} is in Codex hooks.json but not in settings.json"
        assert shape(entries) == shape(claude[key]), key


def test_every_claude_registration_of_a_mirrored_script_is_in_codex():
    # The other direction: widening a hook for Claude only (a second event, a
    # second matcher) must not leave Codex behind unnoticed
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))
    claude = registrations(json.loads(CLAUDE_SETTINGS.read_text()))

    for key, entries in claude.items():
        if key[1] in MIRRORED_SCRIPTS:
            assert (
                key in codex
            ), f"{key} is in settings.json but not in Codex hooks.json"
            assert shape(entries) == shape(codex[key]), key


def test_every_codex_hook_has_a_matching_windows_command():
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))

    for (_, script), entries in codex.items():
        for _, hook in entries:
            assert hook["commandWindows"] == (
                f'python "%USERPROFILE%\\.claude\\hooks\\{script}"'
            ), script


def test_every_codex_hook_script_exists_in_source_tree():
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))

    for _, script in codex:
        assert (HOOKS_SOURCE / f"executable_{script}").is_file(), script


def test_codex_matchers_only_use_tool_names_codex_knows_or_ignores():
    # Codex matches the regex against tool_name and its aliases (apply_patch is
    # also Edit/Write). Other names never match there,
    # which is harmless, but a typo would silently disable the hook.
    claude_tools = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
    codex = registrations(json.loads(CODEX_HOOKS.read_text()))
    for (_, script), entries in codex.items():
        for matcher, _ in entries:
            assert set(matcher.split("|")) <= claude_tools, script
