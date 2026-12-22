#!/usr/bin/env python3
"""Tests for dot_codex/modify_private_config.toml, exercised via the real
chezmoi binary. The file is a chezmoi modify-*template* (not a shebang script)
because Windows cannot execute shebang scripts, so the rendering logic is
validated by chezmoi itself rather than reimplemented here.
"""

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
MODIFY_TEMPLATE = REPO_ROOT / "dot_codex/modify_private_config.toml"

pytestmark = pytest.mark.skipif(shutil.which("chezmoi") is None, reason="chezmoi binary not installed")

OTEL_START = "# BEGIN chezmoi-managed Codex OpenTelemetry"
OTEL_END = "# END chezmoi-managed Codex OpenTelemetry"
OTEL_BLOCK = f"""{OTEL_START}
[otel]
environment = "local"
log_user_prompt = false

[otel.tool_result]
max_bytes = 0

[otel.exporter."otlp-http"]
endpoint = "http://127.0.0.1:4318/v1/logs"
protocol = "binary"

[otel.trace_exporter."otlp-http"]
endpoint = "http://127.0.0.1:4318/v1/traces"
protocol = "binary"

[otel.metrics_exporter."otlp-http"]
endpoint = "http://127.0.0.1:4318/v1/metrics"
protocol = "binary"
{OTEL_END}
"""
OTEL_STALE = f"""{OTEL_START}
[otel]
environment = "old"
{OTEL_END}
"""

# A sub-table rather than `[features] multi_agent_v2 = true` because Codex
# itself writes a `[features]` table into config.toml, and TOML forbids
# defining it twice.
SUBAGENTS_START = "# BEGIN chezmoi-managed Codex subagents"
SUBAGENTS_END = "# END chezmoi-managed Codex subagents"
SUBAGENTS_BLOCK = f"""{SUBAGENTS_START}
[features.multi_agent_v2]
enabled = true
{SUBAGENTS_END}
"""
SUBAGENTS_STALE = f"""{SUBAGENTS_START}
[features.multi_agent_v2]
enabled = false
{SUBAGENTS_END}
"""
ALL_BLOCKS = f"{OTEL_BLOCK}\n{SUBAGENTS_BLOCK}"

# (start, end, current, stale, the other block, already current)
BLOCKS = [
    pytest.param(OTEL_START, OTEL_END, OTEL_BLOCK, OTEL_STALE, SUBAGENTS_BLOCK, id="otel"),
    pytest.param(SUBAGENTS_START, SUBAGENTS_END, SUBAGENTS_BLOCK, SUBAGENTS_STALE, OTEL_BLOCK, id="subagents"),
]
USER_CONFIG = 'model = "gpt-5"\n\n[projects."/work"]\ntrust_level = "trusted"\n'


def render(stdin: str) -> subprocess.CompletedProcess:
    """Run the modify template the way chezmoi does: current file on stdin."""
    # Bytes, not text=True: universal-newline decoding would hide the CRs that
    # the CRLF test is about.
    raw = subprocess.run(
        [
            "chezmoi",
            "--source",
            str(REPO_ROOT),
            "execute-template",
            "--with-stdin",
            MODIFY_TEMPLATE.read_text(),
        ],
        input=stdin.encode(),
        capture_output=True,
    )
    return subprocess.CompletedProcess(raw.args, raw.returncode, raw.stdout.decode(), raw.stderr.decode())


def render_ok(stdin: str) -> str:
    result = render(stdin)
    assert result.returncode == 0, f"chezmoi execute-template failed: {result.stderr}"
    return result.stdout


@pytest.mark.parametrize("current", ["", "   \n\n\t\n"])
def test_blank_input_yields_exactly_the_managed_blocks(current):
    assert render_ok(current) == ALL_BLOCKS


def test_blocks_are_appended_after_stripping_trailing_whitespace():
    assert render_ok(USER_CONFIG + "\n\n  \n") == f"{USER_CONFIG.rstrip()}\n\n{ALL_BLOCKS}"


@pytest.mark.parametrize("start, end, current, stale, other", BLOCKS)
def test_stale_block_is_replaced_and_surroundings_are_untouched(start, end, current, stale, other):
    before = f'model = "gpt-5"\n\n{other}\n'
    after = '\n[projects."/work"]\ntrust_level = "trusted"\n'

    assert render_ok(before + stale + after) == before + current + after


@pytest.mark.parametrize("start, end, current, stale, other", BLOCKS)
def test_stale_block_at_end_of_file_without_trailing_newline_is_replaced(start, end, current, stale, other):
    before = f'model = "gpt-5"\n\n{other}\n'

    assert render_ok(before + stale.rstrip("\n")) == before + current


@pytest.mark.parametrize("start, end, current, stale, other", BLOCKS)
def test_stale_block_in_crlf_file_is_replaced_and_other_lines_keep_their_endings(start, end, current, stale, other):
    # A Windows editor or autocrlf=true checkout can leave CRLF around the
    # block; the update must not abort and must not rewrite unrelated lines.
    model = 'model = "gpt-5"\r\n\r\n'
    after = '\r\n[projects."/work"]\r\ntrust_level = "trusted"\r\n'
    as_crlf = lambda text: text.replace("\n", "\r\n")

    # Managed blocks are always rewritten with LF, the other block included.
    assert (
        render_ok(model + as_crlf(other) + "\r\n" + as_crlf(stale) + after)
        == model + other + "\r\n" + current + after
    )


@pytest.mark.parametrize(
    "current",
    ["", USER_CONFIG, USER_CONFIG + "\n" + OTEL_STALE, USER_CONFIG + "\n" + SUBAGENTS_STALE],
    ids=["empty", "user-config", "stale-otel", "stale-subagents"],
)
def test_rendering_is_idempotent(current):
    once = render_ok(current)

    assert render_ok(once) == once


@pytest.mark.parametrize(
    "current, unmanaged",
    [
        ('[otel]\nenvironment = "prod"\n', "otel"),
        ("[features]\nmulti_agent_v2 = true\n", "multi_agent_v2"),
        ("[features]\nmulti_agent_v2 = false\n", "multi_agent_v2"),
        ("[features.multi_agent_v2]\nenabled = false\n", "multi_agent_v2"),
    ],
    ids=["otel", "features-bool", "features-bool-false", "features-table"],
)
def test_unmanaged_config_for_a_managed_key_is_rejected(current, unmanaged):
    result = render(current)

    assert result.returncode != 0
    assert "unmanaged" in result.stderr
    assert unmanaged in result.stderr


def test_existing_features_table_is_kept_alongside_the_managed_subagents_block():
    # Codex writes its own [features] table (e.g. memories = true); the
    # managed block must coexist with it instead of redefining it.
    parsed = tomllib.loads(render_ok("[features]\nmemories = true\n"))

    assert parsed["features"]["memories"] is True
    assert parsed["features"]["multi_agent_v2"] == {"enabled": True}


@pytest.mark.parametrize("start, end, current, stale, other", BLOCKS)
@pytest.mark.parametrize(
    "broken",
    ["duplicate-pair", "start-without-end", "end-without-start"],
)
def test_malformed_or_duplicate_markers_are_rejected(start, end, current, stale, other, broken):
    cur = {
        "duplicate-pair": stale + stale,
        "start-without-end": f"{start}\n",
        "end-without-start": f"{end}\n",
    }[broken]

    result = render(cur)

    assert result.returncode != 0
    assert "markers" in result.stderr


@pytest.mark.parametrize(
    "current",
    ["model = = broken\n", f"broken = = 1\n{OTEL_STALE}", f"broken = = 1\n{SUBAGENTS_STALE}"],
    ids=["no-markers", "around-otel-block", "around-subagents-block"],
)
def test_invalid_toml_is_rejected(current):
    assert render(current).returncode != 0


def test_output_is_valid_toml_with_the_local_otlp_endpoint_and_subagents_enabled():
    parsed = tomllib.loads(render_ok(USER_CONFIG))

    assert parsed["model"] == "gpt-5"
    assert parsed["otel"]["exporter"]["otlp-http"]["endpoint"] == "http://127.0.0.1:4318/v1/logs"
    assert parsed["features"]["multi_agent_v2"]["enabled"] is True


def test_chezmoi_applies_it_as_a_modify_template_not_an_executed_script(tmp_path):
    # An executed script would also pass this on Linux, so the source marker is
    # asserted separately: it is what makes chezmoi skip the interpreter lookup
    # that fails on Windows.
    assert "chezmoi:modify-template" in MODIFY_TEMPLATE.read_text()

    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    (codex_dir / "config.toml").write_text(USER_CONFIG)
    (tmp_path / "empty.toml").write_text("")

    result = subprocess.run(
        [
            "chezmoi",
            "--source",
            str(REPO_ROOT),
            "--destination",
            str(tmp_path),
            "--config",
            str(tmp_path / "empty.toml"),
            "--persistent-state",
            str(tmp_path / "state.boltdb"),
            "cat",
            str(codex_dir / "config.toml"),
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, f"chezmoi cat failed: {result.stderr}"
    assert result.stdout == f"{USER_CONFIG.rstrip()}\n\n{ALL_BLOCKS}"
