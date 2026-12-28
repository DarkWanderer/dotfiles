#!/usr/bin/env python3
"""Guards for Claude Code settings that are easy to lose when Claude Code
rewrites ~/.claude/settings.json and the result is copied back into the repo.
"""

import json
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
CLAUDE_SETTINGS = REPO_ROOT / "dot_claude/settings.json"
HOOKS_SOURCE = REPO_ROOT / "dot_claude/hooks"
PREFIX = "~/.claude/hooks/"


def matchers(event: str, script: str) -> list[str]:
    """Matchers of every `event` group that runs `script`."""
    settings = json.loads(CLAUDE_SETTINGS.read_text())
    return [
        group["matcher"]
        for group in settings["hooks"].get(event, [])
        for hook in group["hooks"]
        if hook["command"] == f"{PREFIX}{script}"
    ]


def test_remote_control_enabled_for_all_sessions():
    settings = json.loads(CLAUDE_SETTINGS.read_text())

    # Strict `is True`: the key also accepts "default" (follow org policy), which
    # would silently leave Remote Control off on accounts where it isn't enabled.
    assert settings.get("remoteControlAtStartup") is True


def test_privileged_docker_containers_are_denied():
    settings = json.loads(CLAUDE_SETTINGS.read_text())

    # A privileged systemd container wiped the WSL host's binfmt_misc table
    assert "Bash(docker * --privileged*)" in settings["permissions"]["deny"]


def test_default_model_is_fable():
    settings = json.loads(CLAUDE_SETTINGS.read_text())

    assert settings.get("model") == "fable"


def test_auto_mode_extends_default_rules():
    auto_mode = json.loads(CLAUDE_SETTINGS.read_text())["autoMode"]

    # Without "$defaults" a list replaces the built-in rules instead of extending them
    assert auto_mode["allow"][0] == "$defaults"
    assert {"$defaults", "Bash(kubectl delete:*)"} <= set(auto_mode["soft_deny"])


def test_docs_lint_runs_after_edit_and_write():
    assert matchers("PostToolUse", "docs-lint.py") == ["Edit|Write"]


def test_intent_guard_runs_before_every_file_tool():
    [matcher] = matchers("PreToolUse", "intent-guard.py")

    # Bash is left out on purpose: the guard is a path check, not a shell parser
    assert set(matcher.split("|")) == {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def test_intent_guard_only_runs_before_a_tool_call():
    # A PostToolUse guard would report the damage instead of preventing it
    assert matchers("PostToolUse", "intent-guard.py") == []


def test_every_registered_hook_script_exists_in_source_tree():
    settings = json.loads(CLAUDE_SETTINGS.read_text())

    for event, groups in settings["hooks"].items():
        for group in groups:
            for hook in group["hooks"]:
                command = hook["command"]
                assert command.startswith(PREFIX), command
                script = HOOKS_SOURCE / f"executable_{command.removeprefix(PREFIX)}"
                assert script.is_file(), f"{event}: {command} has no source at {script}"
