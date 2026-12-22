#!/usr/bin/env python3
"""Tests for the intent-guard.py PreToolUse hook."""

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).parent.parent / "dot_claude/hooks/executable_intent-guard.py"


def run_hook(payload, stdin: str | None = None):
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=stdin if stdin is not None else json.dumps(payload),
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def tool(name, cwd=None, **tool_input):
    payload = {"tool_name": name, "tool_input": tool_input}
    if cwd is not None:
        payload["cwd"] = str(cwd)
    return payload


def blocked(payload):
    rc, out, err = run_hook(payload)
    assert out == ""
    if rc == 0:
        return False
    assert rc == 2
    assert "docs/intent holds human-written intent" in err
    assert "agents must not modify it" in err
    assert "Ask the user to make the change." in err
    return True


def patch(*lines):
    return "\n".join(["*** Begin Patch", *lines, "*** End Patch", ""])


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "docs" / "intent").mkdir(parents=True)
    (tmp_path / "docs" / "intent" / "vision.md").write_text("why\n")
    (tmp_path / "docs" / "architecture").mkdir()
    return tmp_path


# --- file tools ------------------------------------------------------------


@pytest.mark.parametrize("name", ["Edit", "Write", "MultiEdit"])
def test_file_tools_are_blocked_under_docs_intent(repo, name):
    assert blocked(tool(name, file_path=str(repo / "docs/intent/vision.md")))
    assert blocked(tool(name, file_path=str(repo / "docs/intent/new/deep.md")))
    assert blocked(tool(name, file_path=str(repo / "sub/docs/intent/x.md")))


def test_notebook_edit_is_blocked_by_notebook_path(repo):
    assert blocked(
        tool("NotebookEdit", notebook_path=str(repo / "docs/intent/n.ipynb"))
    )
    assert not blocked(tool("NotebookEdit", notebook_path=str(repo / "docs/n.ipynb")))


def test_message_names_the_target(repo):
    path = str(repo / "docs/intent/vision.md")
    _, _, err = run_hook(tool("Write", file_path=path))
    assert err.startswith(f"Blocked: {path} would modify docs/intent.")


def test_paths_outside_docs_intent_are_allowed(repo):
    for rel in (
        "docs/architecture/design.md",
        "docs/README.md",
        "docs/intents/x.md",
        "docs/intent.md",
        "docs-intent/x.md",
        "mydocs/intent/x.md",
        "intent/x.md",
        "intent/docs/x.md",
        "src/main.py",
    ):
        assert not blocked(tool("Write", file_path=str(repo / rel))), rel


def test_docs_intent_directory_itself_is_blocked(repo):
    assert blocked(tool("Write", file_path=str(repo / "docs/intent")))


def test_component_match_is_case_insensitive(repo):
    assert blocked(tool("Write", file_path=str(repo / "Docs/INTENT/x.md")))


def test_dotdot_into_docs_intent_is_blocked_and_out_of_it_is_allowed(repo):
    assert blocked(
        tool("Write", file_path=str(repo / "docs/architecture/../intent/x.md"))
    )
    assert blocked(tool("Write", file_path=str(repo / "src/../docs/./intent/x.md")))
    assert not blocked(
        tool("Write", file_path=str(repo / "docs/intent/../architecture/x.md"))
    )


def test_symlink_into_docs_intent_is_blocked(repo):
    (repo / "notes").symlink_to(repo / "docs" / "intent")
    (repo / "alias.md").symlink_to(repo / "docs" / "intent" / "vision.md")
    assert blocked(tool("Write", file_path=str(repo / "notes/x.md")))
    assert blocked(tool("Edit", file_path=str(repo / "notes/vision.md")))
    assert blocked(tool("Write", file_path=str(repo / "alias.md")))


def test_symlink_out_of_docs_intent_is_still_blocked(repo):
    # The path as written is under docs/intent, wherever the link leads
    elsewhere = repo / "elsewhere"
    elsewhere.mkdir()
    (repo / "docs" / "intent" / "out").symlink_to(elsewhere)
    assert blocked(tool("Write", file_path=str(repo / "docs/intent/out/x.md")))


def test_symlink_loop_does_not_crash(repo):
    (repo / "a").symlink_to(repo / "b")
    (repo / "b").symlink_to(repo / "a")
    assert not blocked(tool("Write", file_path=str(repo / "a/x.md")))


def test_relative_path_is_resolved_against_the_session_cwd(repo):
    assert blocked(tool("Write", cwd=repo, file_path="docs/intent/x.md"))
    assert blocked(tool("Write", cwd=repo / "docs", file_path="intent/x.md"))
    assert blocked(tool("Write", cwd=repo / "docs" / "intent", file_path="x.md"))
    assert not blocked(tool("Write", cwd=repo, file_path="docs/architecture/x.md"))


# --- apply_patch (Codex) ---------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        "*** Add File: docs/intent/new.md",
        "*** Update File: docs/intent/vision.md",
        "*** Delete File: docs/intent/vision.md",
        "  *** Add File: docs/intent/new.md",
        "\t*** Delete File: docs/intent/vision.md",
    ],
)
def test_apply_patch_touching_docs_intent_is_blocked(repo, header):
    assert blocked(tool("apply_patch", repo, command=patch(header, "+x")))


def test_apply_patch_moving_into_or_out_of_docs_intent_is_blocked(repo):
    into = patch(
        "*** Update File: notes.md", "  *** Move to: docs/intent/notes.md", "+x"
    )
    out_of = patch(
        "*** Update File: docs/intent/vision.md", "*** Move to: docs/vision.md", "+x"
    )
    assert blocked(tool("apply_patch", repo, command=into))
    assert blocked(tool("apply_patch", repo, command=out_of))


def test_apply_patch_elsewhere_is_allowed_even_if_it_mentions_the_path(repo):
    command = patch(
        "*** Update File: docs/architecture/design.md",
        "+mentions docs/intent/vision.md in text",
        "  *** Add File: src/x.py",
        "+x",
    )
    assert not blocked(tool("apply_patch", repo, command=command))


def test_apply_patch_paths_are_relative_to_the_session_cwd(repo):
    command = patch("*** Update File: intent/vision.md", "+x")
    assert blocked(tool("apply_patch", repo / "docs", command=command))
    assert not blocked(tool("apply_patch", repo, command=command))


# --- scope and robustness --------------------------------------------------


def test_read_tools_are_ignored(repo):
    for name in ("Read", "Grep", "Glob", "LS"):
        assert not blocked(tool(name, file_path=str(repo / "docs/intent/vision.md")))


def test_bash_is_not_checked_by_design(repo):
    # A reminder for cooperative agents, not a security boundary
    assert not blocked(tool("Bash", repo, command="rm -rf docs/intent"))
    assert not blocked(tool("Bash", repo, command="echo x > docs/intent/vision.md"))


def test_malformed_stdin_exits_0():
    assert run_hook(None, stdin="not json")[0] == 0
    assert run_hook(None, stdin="")[0] == 0
    assert run_hook(None, stdin="[]")[0] == 0
    assert run_hook(None, stdin="null")[0] == 0
    assert run_hook({"tool_input": None})[0] == 0
    assert run_hook({"tool_input": "x"})[0] == 0
    assert run_hook({"tool_input": {"file_path": 5}})[0] == 0
    assert run_hook({"tool_name": "apply_patch", "tool_input": {"command": 5}})[0] == 0
    assert run_hook({"tool_name": "Write"})[0] == 0
    assert (
        run_hook({"tool_name": "Write", "cwd": 5, "tool_input": {"file_path": "x"}})[0]
        == 0
    )


def test_annotations_are_not_evaluated_at_import():
    # `X | None` annotations raise at import on an old Python without this, and
    # an import error exits 1 where a hook must exit 0
    body = [
        n
        for n in ast.parse(HOOK.read_text()).body
        if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
    ]
    assert isinstance(body[0], ast.ImportFrom)
    assert body[0].module == "__future__"
    assert [a.name for a in body[0].names] == ["annotations"]
