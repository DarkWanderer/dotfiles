#!/usr/bin/env python3
"""Tests for dot_codex/rules/default.rules.tmpl, exercised via the real chezmoi
binary so the template is validated the same way chezmoi itself would render
it, not by reimplementing its Go-template logic in Python.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
TEMPLATE = REPO_ROOT / "dot_codex/rules/default.rules.tmpl"

pytestmark = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="chezmoi binary not installed"
)


def render(source_dir: Path) -> str:
    template_text = TEMPLATE.read_text()
    result = subprocess.run(
        ["chezmoi", "--source", str(source_dir), "execute-template"],
        input=template_text,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"chezmoi execute-template failed: {result.stderr}"
    return result.stdout


def test_fixture_permissions_render_expected_rules(tmp_path):
    settings = {
        "permissions": {
            "allow": [
                "Bash(git:*)",  # plain single-word -> allow
                "Bash(kubectl get:*)",  # multi-word -> allow
                "Bash(RUST_BACKTRACE=1 cargo:*)",  # env-prefixed -> skipped
                "Bash(tee /tmp/*)",  # path-scoped -> skipped
                "Edit(*)",  # non-Bash -> skipped
            ],
            "deny": [
                "Bash(docker * --privileged*)",  # mid-pattern wildcard -> skipped
                "Bash(sudo:*)",
            ],
            "ask": ["Bash(buf push:*)"],
        }
    }
    claude_dir = tmp_path / "dot_claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(json.dumps(settings))

    output = render(tmp_path)

    expected = (
        'prefix_rule(pattern=["git"], decision="allow")\n'
        'prefix_rule(pattern=["kubectl", "get"], decision="allow")\n'
        "\n"
        'prefix_rule(pattern=["sudo"], decision="forbidden")\n'
        "\n"
        'prefix_rule(pattern=["buf", "push"], decision="prompt")\n'
    )
    assert output == expected


def test_real_repo_source_renders_expected_and_excludes_skipped():
    output = render(REPO_ROOT)

    assert 'prefix_rule(pattern=["git"], decision="allow")' in output
    assert 'prefix_rule(pattern=["sudo"], decision="forbidden")' in output
    assert "RUST_BACKTRACE" not in output
    assert "tee" not in output
    # Codex rules match command prefixes only, so a flag deny can't be expressed
    assert "--privileged" not in output
