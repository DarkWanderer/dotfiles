#!/usr/bin/env python3
"""Tests for the sccache shell snippet, systemd user unit and enable script.

The templates render through the real chezmoi binary with an empty config, and
the rendered scripts run with a scrubbed environment and stub commands, so
neither the host's sccache nor its systemd user manager is touched.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SNIPPET = REPO_ROOT / "dot_bashrc.d/08-sccache.tmpl"
UNIT = REPO_ROOT / "dot_config/systemd/user/sccache.service.tmpl"
ENABLE_SCRIPT = REPO_ROOT / "run_onchange_after_start-sccache.sh.tmpl"
INSTALL_SCRIPT = REPO_ROOT / "run_onchange_after_install-software.py.tmpl"
GIB = 1024**3
HOME = "/home/test"

needs_posix = pytest.mark.skipif(
    os.name == "nt", reason="the rendered scripts only deploy on Linux and macOS"
)
pytestmark = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="chezmoi binary not installed"
)


@pytest.fixture
def render(tmp_path):
    config = tmp_path / "chezmoi.toml"
    config.touch()

    def run(
        template: Path, os_name: str = "linux", source: Path = REPO_ROOT, **data
    ) -> str:
        result = subprocess.run(
            [
                "chezmoi",
                "--config",
                str(config),
                "--source",
                str(source),
                "--override-data",
                json.dumps({"chezmoi": {"os": os_name}, **data}),
                "execute-template",
            ],
            input=template.read_text(),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"execute-template failed: {result.stderr}"
        return result.stdout

    return run


def stub(directory: Path, name: str, body: str = "exit 0") -> None:
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def unit_environment(unit: str) -> dict[str, str]:
    prefix = "Environment="
    return dict(
        line.removeprefix(prefix).split("=", 1)
        for line in unit.splitlines()
        if line.startswith(prefix)
    )


def shell_exports(snippet: str, path: Path) -> dict[str, str]:
    """Sources the snippet with only `path` on PATH; returns the sccache variables."""
    result = subprocess.run(
        ["/bin/sh", "-eu", "-c", f"{snippet}\nexec /usr/bin/env"],
        env={"PATH": str(path), "HOME": HOME},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    env = dict(line.split("=", 1) for line in result.stdout.splitlines())
    return {
        k: v for k, v in env.items() if k.startswith("SCCACHE_") or k == "RUSTC_WRAPPER"
    }


# --- cache settings ---------------------------------------------------------


def test_cache_size_is_50_gib(render):
    size = unit_environment(render(UNIT))["SCCACHE_CACHE_SIZE"]
    # sccache reads a single K/M/G/T suffix as a power of 1024 and refuses to
    # start on anything else, "50GB" and "50GiB" included.
    assert size[-1] == "G"
    assert int(size[:-1]) * GIB == 50 * GIB


@needs_posix
@pytest.mark.parametrize("os_name", ["linux", "darwin"])
def test_cache_dir_is_under_the_home_cache_directory(render, tmp_path, os_name):
    exports = shell_exports(render(SNIPPET, os_name), tmp_path / "empty")
    assert exports["SCCACHE_DIR"] == f"{HOME}/.cache/sccache"


@needs_posix
@pytest.mark.parametrize(
    "data", [{}, {"sccache": {"cacheSize": "7G", "cacheDir": "elsewhere/cache"}}]
)
@pytest.mark.parametrize("variable", ["SCCACHE_CACHE_SIZE", "SCCACHE_DIR"])
def test_snippet_and_unit_agree(render, tmp_path, variable, data):
    shell = shell_exports(render(SNIPPET, **data), tmp_path / "empty")
    unit = unit_environment(render(UNIT, **data))
    # systemd expands %h to the user's home directory.
    assert shell[variable] == unit[variable].replace("%h", HOME)


# --- shell snippet ----------------------------------------------------------


@needs_posix
@pytest.mark.parametrize("os_name", ["linux", "darwin"])
def test_snippet_wraps_rustc_when_sccache_is_on_path(render, tmp_path, os_name):
    stub(tmp_path / "bin", "sccache")
    exports = shell_exports(render(SNIPPET, os_name), tmp_path / "bin")
    assert exports["RUSTC_WRAPPER"] == "sccache"


@needs_posix
def test_snippet_leaves_rustc_alone_without_sccache(render, tmp_path):
    exports = shell_exports(render(SNIPPET), tmp_path / "empty")
    assert "RUSTC_WRAPPER" not in exports


def test_snippet_is_not_deployed_on_windows(render):
    assert render(SNIPPET, "windows").strip() == ""


def test_snippet_loads_after_path_setup():
    names = sorted(p.name for p in (REPO_ROOT / "dot_bashrc.d").iterdir())
    assert names.index(SNIPPET.name) > names.index("02-path")


# --- systemd unit -----------------------------------------------------------


def test_unit_runs_a_permanent_foreground_server(render):
    unit = render(UNIT)
    assert unit_environment(unit) == {
        "SCCACHE_START_SERVER": "1",
        "SCCACHE_NO_DAEMON": "1",
        "SCCACHE_IDLE_TIMEOUT": "0",
        "SCCACHE_CACHE_SIZE": "50G",
        "SCCACHE_DIR": "%h/.cache/sccache",
    }
    lines = unit.splitlines()
    assert "ExecStart=%h/.local/bin/sccache" in lines
    assert "WantedBy=default.target" in lines


@pytest.mark.parametrize("template", [UNIT, ENABLE_SCRIPT], ids=lambda p: p.name)
@pytest.mark.parametrize("os_name", ["darwin", "windows"])
def test_systemd_files_are_linux_only(render, template, os_name):
    assert render(template, os_name).strip() == ""


# --- enable script ----------------------------------------------------------


def test_enable_script_runs_after_the_installer():
    # chezmoi orders scripts by target name, without the attribute prefix.
    enable, install = (
        p.name.removeprefix("run_onchange_after_")
        for p in (ENABLE_SCRIPT, INSTALL_SCRIPT)
    )
    assert enable > install


@pytest.mark.parametrize("key", ["cacheSize", "cacheDir"])
def test_enable_script_reruns_when_cache_settings_change(render, key):
    assert render(ENABLE_SCRIPT) != render(ENABLE_SCRIPT, sccache={key: "7G"})


@pytest.mark.parametrize(
    ("changed", "replacement"),
    [
        (UNIT, ("RestartSec=", "RestartSec=1")),
        (REPO_ROOT / "software/sccache.yaml", ('version: "', 'version: "9')),
    ],
    ids=["unit", "version"],
)
def test_enable_script_reruns_when_unit_or_version_changes(
    render, tmp_path, changed, replacement
):
    copy = tmp_path / "source"
    for name in (".chezmoidata.yaml", "software", "dot_config"):
        src = REPO_ROOT / name
        if src.is_dir():
            shutil.copytree(src, copy / name)
        else:
            copy.mkdir()
            shutil.copy(src, copy / name)
    before = render(ENABLE_SCRIPT, source=copy)
    target = copy / changed.relative_to(REPO_ROOT)
    old, new = replacement
    assert old in target.read_text()
    target.write_text(target.read_text().replace(old, new))
    assert render(ENABLE_SCRIPT, source=copy) != before


def run_enable_script(script: str, bin_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/sh", "-c", script],
        env={"PATH": str(bin_dir)},
        capture_output=True,
        text=True,
    )


@needs_posix
def test_enable_script_enables_and_restarts(render, tmp_path):
    log = tmp_path / "log"
    stub(tmp_path / "bin", "systemctl", f'echo "$*" >> "{log}"')
    result = run_enable_script(render(ENABLE_SCRIPT), tmp_path / "bin")
    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines()[-3:] == [
        "--user daemon-reload",
        "--user enable sccache.service",
        "--user restart sccache.service",
    ]


@needs_posix
@pytest.mark.parametrize("has_systemctl", [False, True])
def test_enable_script_tolerates_missing_user_manager(render, tmp_path, has_systemctl):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if has_systemctl:
        stub(bin_dir, "systemctl", "echo 'Failed to connect to bus' >&2; exit 1")
    result = run_enable_script(render(ENABLE_SCRIPT), bin_dir)
    assert result.returncode == 0, result.stderr
