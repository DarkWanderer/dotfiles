#!/usr/bin/env python3
"""Tests for the Codex custom-agent setup: the `worker` agent definition and
the Codex-only routing section appended to AGENTS.md.

chezmoi-dependent checks run through the real binary so deployment paths and
template rendering are validated the same way chezmoi itself would do it.
"""

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
WORKER = REPO_ROOT / "dot_codex/agents/worker.toml"
AGENTS_TEMPLATE = REPO_ROOT / "dot_codex/AGENTS.md.tmpl"
CLAUDE_MD = REPO_ROOT / "dot_claude/CLAUDE.md"
ROUTING_HEADING = "## Model routing (Codex)"

needs_chezmoi = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="chezmoi binary not installed"
)


@pytest.fixture(scope="module")
def worker() -> dict:
    return tomllib.loads(WORKER.read_text())


def test_worker_agent_is_pinned_to_sol_with_high_effort(worker):
    assert worker["name"] == "worker"
    assert worker["model"] == "gpt-6.1-sol"
    assert worker["model_reasoning_effort"] == "high"


@pytest.mark.parametrize("field", ["description", "developer_instructions"])
def test_worker_agent_required_text_fields_are_non_empty(worker, field):
    assert isinstance(worker[field], str)
    assert worker[field].strip()


@needs_chezmoi
def test_worker_agent_deploys_to_codex_agents_dir(tmp_path):
    result = subprocess.run(
        [
            "chezmoi",
            "--source",
            str(REPO_ROOT),
            "--destination",
            str(tmp_path),
            "managed",
            "--include=files",
            "--path-style=relative",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"chezmoi managed failed: {result.stderr}"
    assert ".codex/agents/worker.toml" in result.stdout.splitlines()


@pytest.fixture(scope="module")
def rendered_agents_md() -> str:
    if shutil.which("chezmoi") is None:
        pytest.skip("chezmoi binary not installed")
    result = subprocess.run(
        ["chezmoi", "--source", str(REPO_ROOT), "execute-template"],
        input=AGENTS_TEMPLATE.read_text(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"chezmoi execute-template failed: {result.stderr}"
    return result.stdout


def test_agents_md_still_starts_with_claude_md_content(rendered_agents_md):
    assert rendered_agents_md.startswith(CLAUDE_MD.read_text())


def test_agents_md_appends_codex_routing_after_a_blank_line(rendered_agents_md):
    claude = CLAUDE_MD.read_text()
    assert claude.endswith("\n"), "separator logic below assumes a trailing newline"

    tail = rendered_agents_md[len(claude) :]

    # Exactly one blank line between the included file and the new section.
    assert tail.startswith(f"\n{ROUTING_HEADING}\n")
    assert rendered_agents_md.endswith("\n")


def test_codex_routing_delegates_implementation_to_worker_agent(rendered_agents_md):
    section = rendered_agents_md.split(ROUTING_HEADING, 1)[1].lower()

    assert "`worker`" in section
    assert "delegate" in section
    assert "implement" in section
