#!/usr/bin/env python3
"""Tests for the format-after-edit.py PostToolUse hook.

Hermetic: real formatters (rustfmt, goimports, etc.) may already be installed
on the host, so stub executables are prepended onto PATH via monkeypatch,
which resolves ahead of any real binary and is auto-reverted after each test.
"""

import importlib.util
import io
import json
import os
import stat
import sys
from pathlib import Path

HOOK = Path(__file__).parent.parent / "dot_claude/hooks/executable_format-after-edit.py"

_spec = importlib.util.spec_from_file_location("format_after_edit", HOOK)
format_after_edit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(format_after_edit)


def make_stub(bin_dir: Path, name: str, record_file: Path) -> Path:
    """Write an executable stub that appends its args (tab-joined) to record_file."""
    script = (
        "import sys\n"
        "with open(" + repr(str(record_file)) + ", 'a') as f:\n"
        "    f.write('\\t'.join(sys.argv[1:]) + '\\n')\n"
    )
    if os.name == "nt":
        # Windows ignores shebangs and shutil.which only finds PATHEXT
        # extensions, so a .cmd shim runs the script under this interpreter.
        (bin_dir / f"{name}.py").write_text(script)
        stub = bin_dir / f"{name}.cmd"
        stub.write_text(f'@"{sys.executable}" "%~dp0{name}.py" %*\r\n')
        return stub
    stub = bin_dir / name
    stub.write_text("#!/usr/bin/env python3\n" + script)
    stub.chmod(0o755)
    return stub


def invoke(monkeypatch, file_path: Path) -> None:
    """Feed the hook's main() a PostToolUse-style payload naming file_path."""
    payload = json.dumps({"tool_input": {"file_path": str(file_path)}})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    format_after_edit.main()


def test_go_file_invokes_goimports_stub(tmp_path, monkeypatch):
    target = tmp_path / "main.go"
    target.write_text("package main\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "record.txt"
    make_stub(bin_dir, "goimports", record)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    invoke(monkeypatch, target)

    assert record.read_text() == f"-format-only\t-w\t{target}\n"


def test_formatter_launched_by_resolved_path(tmp_path, monkeypatch):
    """Windows starts a bare name only as .exe, so a .cmd shim must be run by
    the path shutil.which() found."""
    target = tmp_path / "main.go"
    target.write_text("package main\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = make_stub(bin_dir, "goimports", tmp_path / "record.txt")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    launched = []
    monkeypatch.setattr(
        format_after_edit.subprocess, "run", lambda cmd, **_: launched.append(cmd)
    )

    invoke(monkeypatch, target)

    assert [os.path.normcase(cmd[0]) for cmd in launched] == [os.path.normcase(str(stub))]


def test_rs_file_invokes_rustfmt_stub_with_edition(tmp_path, monkeypatch):
    target = tmp_path / "main.rs"
    target.write_text("fn main() {}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "record.txt"
    make_stub(bin_dir, "rustfmt", record)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    invoke(monkeypatch, target)

    assert record.read_text() == f"--edition\t2024\t{target}\n"


def test_formatter_binary_not_on_path_is_noop(tmp_path, monkeypatch):
    """`.py` maps to black, but black is absent from PATH: no invocation, no exception."""
    target = tmp_path / "main.py"
    target.write_text("x = 1\n")
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    # Replace (not prepend) PATH so a real formatter already installed on the
    # host can't accidentally satisfy shutil.which().
    monkeypatch.setenv("PATH", str(empty_bin))

    invoke(monkeypatch, target)  # must not raise


def test_unknown_or_missing_extension_is_noop(tmp_path, monkeypatch):
    no_ext = tmp_path / "README"
    no_ext.write_text("hello\n")
    unknown_ext = tmp_path / "notes.bogusext"
    unknown_ext.write_text("hello\n")

    invoke(monkeypatch, no_ext)  # must not raise
    invoke(monkeypatch, unknown_ext)  # must not raise


def test_missing_file_path_in_tool_input_is_noop(monkeypatch):
    """NotebookEdit-style payload carries notebook_path, not file_path."""
    payload = json.dumps({"tool_input": {"notebook_path": "/some/notebook.ipynb"}})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))

    format_after_edit.main()  # must not raise


def invoke_codex(monkeypatch, cwd: Path, patch: str) -> None:
    """Feed main() a Codex apply_patch payload: no file_path, raw patch in command."""
    payload = json.dumps(
        {"cwd": str(cwd), "tool_name": "apply_patch", "tool_input": {"command": patch}}
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    format_after_edit.main()


def patch_of(*lines: str) -> str:
    return "\n".join(["*** Begin Patch", *lines, "*** End Patch", ""])


def go_stub_env(tmp_path: Path, monkeypatch) -> Path:
    """Install a goimports stub and return the file it records invocations to."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "record.txt"
    make_stub(bin_dir, "goimports", record)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return record


def test_codex_relative_path_resolved_against_payload_cwd(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "main.go"
    target.write_text("package main\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    record = go_stub_env(tmp_path, monkeypatch)
    # Proves the payload cwd wins over the hook process's own cwd.
    monkeypatch.chdir(elsewhere)

    invoke_codex(monkeypatch, repo, patch_of("*** Update File: main.go", "@@", "-a", "+b"))

    assert record.read_text() == f"-format-only\t-w\t{target}\n"


def test_codex_absolute_path_used_as_is(tmp_path, monkeypatch):
    target = tmp_path / "abs.go"
    target.write_text("package main\n")
    record = go_stub_env(tmp_path, monkeypatch)

    invoke_codex(
        monkeypatch,
        tmp_path / "unrelated",
        patch_of(f"*** Add File: {target}", "+package main"),
    )

    assert record.read_text() == f"-format-only\t-w\t{target}\n"


def test_codex_multi_file_patch_formats_each_file_once(tmp_path, monkeypatch):
    for name in ("a.go", "b.go"):
        (tmp_path / name).write_text("package main\n")
    record = go_stub_env(tmp_path, monkeypatch)

    invoke_codex(
        monkeypatch,
        tmp_path,
        patch_of(
            "*** Update File: a.go",
            "@@",
            "-x",
            "+y",
            "*** Add File: b.go",
            "+package main",
            "*** Update File: a.go",
            "@@",
            "-y",
            "+z",
        ),
    )

    assert record.read_text().splitlines() == [
        f"-format-only\t-w\t{tmp_path / 'a.go'}",
        f"-format-only\t-w\t{tmp_path / 'b.go'}",
    ]


def test_codex_move_to_formats_only_destination(tmp_path, monkeypatch):
    # a.go no longer exists after the move; only b.go is on disk.
    (tmp_path / "b.go").write_text("package main\n")
    record = go_stub_env(tmp_path, monkeypatch)

    invoke_codex(
        monkeypatch,
        tmp_path,
        patch_of("*** Update File: a.go", "*** Move to: b.go", "@@", "-x", "+y"),
    )

    assert record.read_text() == f"-format-only\t-w\t{tmp_path / 'b.go'}\n"


def test_codex_delete_only_patch_is_noop(tmp_path, monkeypatch):
    (tmp_path / "gone.go").write_text("package main\n")
    record = go_stub_env(tmp_path, monkeypatch)

    invoke_codex(monkeypatch, tmp_path, patch_of("*** Delete File: gone.go"))

    assert not record.exists()


def test_codex_command_missing_or_not_a_string_is_noop(tmp_path, monkeypatch):
    record = go_stub_env(tmp_path, monkeypatch)

    for tool_input in ({}, {"command": None}, {"command": ["apply_patch", "x"]}):
        payload = json.dumps({"cwd": str(tmp_path), "tool_input": tool_input})
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
        format_after_edit.main()  # must not raise

    assert not record.exists()


def test_codex_formatter_failure_does_not_skip_remaining_files(tmp_path, monkeypatch):
    for name in ("a.go", "b.go"):
        (tmp_path / name).write_text("package main\n")
    record = go_stub_env(tmp_path, monkeypatch)
    real_run = format_after_edit.subprocess.run
    calls = []

    def flaky_run(cmd, *args, **kwargs):
        calls.append(cmd[-1])
        if len(calls) == 1:
            raise OSError("formatter blew up")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(format_after_edit.subprocess, "run", flaky_run)

    invoke_codex(
        monkeypatch,
        tmp_path,
        patch_of("*** Update File: a.go", "@@", "-x", "+y", "*** Update File: b.go", "@@", "-x", "+y"),
    )

    assert calls == [str(tmp_path / "a.go"), str(tmp_path / "b.go")]
    assert record.read_text() == f"-format-only\t-w\t{tmp_path / 'b.go'}\n"
