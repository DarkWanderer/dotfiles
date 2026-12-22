#!/usr/bin/env python3
"""Tests for the statusline-command.py status line renderer.

`build()` is pure (dict in, list out), so it's loaded directly via
importlib rather than shelled out to like the other tests in this
directory — there's no established import pattern for a hyphenated
executable_*.py file elsewhere in the repo, so this introduces one using
the standard spec_from_file_location approach.
"""

import importlib.util
import os
from pathlib import Path

MODULE_PATH = (
    Path(__file__).parent.parent / "dot_claude/executable_statusline-command.py"
)
_spec = importlib.util.spec_from_file_location("statusline_command", MODULE_PATH)
statusline_command = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(statusline_command)

HOME = "/home/oleg"
# build() splits on os.sep, which is a backslash on Windows.
SEP = os.sep


def _stub_home(monkeypatch, home=HOME):
    monkeypatch.setattr(statusline_command.os.path, "expanduser", lambda p: home)


def _stub_no_git(monkeypatch):
    monkeypatch.setattr(statusline_command, "git_branch", lambda cwd: "")


def test_cwd_exactly_home(monkeypatch):
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    assert statusline_command.build({"cwd": HOME}) == ["~"]


def test_cwd_under_home(monkeypatch):
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    assert statusline_command.build({"cwd": f"{HOME}{SEP}x{SEP}y"}) == [f"~{SEP}x{SEP}y"]


def test_cwd_extends_home_without_separator_unchanged(monkeypatch):
    """A sibling directory sharing home as a string prefix (no separator
    between them) must render as the full path, not get clipped to '~'."""
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    cwd = f"{HOME}-projects/foo"
    assert statusline_command.build({"cwd": cwd}) == [cwd]


def test_empty_input_returns_empty_list(monkeypatch):
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    assert statusline_command.build({}) == []


def test_malformed_fields_do_not_raise(monkeypatch):
    """Each segment is independently try/except-wrapped; garbage shapes in
    unrelated fields must not raise or take down the whole status line."""
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    data = {
        "model": "not-a-dict",
        "cost": {"total_cost_usd": "not-a-number"},
        "rate_limits": {"five_hour": {"used_percentage": "not-a-number"}},
    }

    assert statusline_command.build(data) == []


def test_full_payload(monkeypatch):
    _stub_home(monkeypatch)
    _stub_no_git(monkeypatch)

    now = 1_000_000
    monkeypatch.setattr(statusline_command.time, "time", lambda: now)

    data = {
        "model": {"display_name": "Sonnet 5"},
        "effort": {"level": "high"},
        "output_style": {"name": "concise"},
        "workspace": {"current_dir": f"{HOME}{SEP}project"},
        "context_window": {"used_percentage": 42.4},
        "rate_limits": {"five_hour": {"used_percentage": 30, "resets_at": now + 3661}},
        "cost": {"total_cost_usd": 1.2345},
    }

    assert statusline_command.build(data) == [
        "Sonnet 5 (high)",
        "[concise]",
        "ctx 42%",
        "5h 70% left (1h1m)",
        "$1.2345",
        f"~{SEP}project",
    ]


if __name__ == "__main__":
    import sys

    print("This test file uses pytest fixtures (monkeypatch); run via:")
    print("  python3 -m pytest tests/test_statusline_command.py -q")
    sys.exit(0)
