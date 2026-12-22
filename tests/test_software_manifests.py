#!/usr/bin/env python3
"""Tests for the software/*.yaml manifests and the chezmoi script that feeds
them to the installer.

The rendering tests go through the real chezmoi binary, since the YAML is
parsed by its fromYaml and not by Python.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SOFTWARE = REPO_ROOT / "software"
SCRIPT_TEMPLATE = REPO_ROOT / "run_onchange_after_install-software.py.tmpl"
MANIFEST_FILES = sorted(SOFTWARE.glob("*.yaml"))
RENOVATE_LINE = re.compile(
    r"^# renovate: datasource=github-releases depName=(\S+) extractVersion=\S+$"
)

needs_chezmoi = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="chezmoi binary not installed"
)


def load_installer():
    spec = importlib.util.spec_from_file_location(
        "software_installer_for_manifests", SOFTWARE / "installer.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def render_script() -> str:
    result = subprocess.run(
        ["chezmoi", "--source", str(REPO_ROOT), "execute-template"],
        input=SCRIPT_TEMPLATE.read_text(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"chezmoi execute-template failed: {result.stderr}"
    return result.stdout


def embedded_manifests() -> list:
    """Runs the rendered script against a stub installer and returns what it passed."""
    calls = []
    stub = types.ModuleType("installer")
    stub.main = lambda manifests: calls.append(manifests) or 0
    saved_path, saved_module = list(sys.path), sys.modules.get("installer")
    sys.modules["installer"] = stub
    try:
        with pytest.raises(SystemExit) as exit_info:
            exec(
                compile(render_script(), str(SCRIPT_TEMPLATE), "exec"),
                {"__name__": "__main__"},
            )
    finally:
        sys.path[:] = saved_path
        if saved_module is None:
            sys.modules.pop("installer", None)
        else:
            sys.modules["installer"] = saved_module
    assert exit_info.value.code == 0
    assert len(calls) == 1
    return calls[0]


def test_manifests_exist():
    assert MANIFEST_FILES, "no software manifests found"


@pytest.mark.parametrize("path", MANIFEST_FILES, ids=lambda p: p.name)
def test_pinned_github_version_is_tracked_by_renovate(path):
    lines = path.read_text().splitlines()
    version_idx = next(
        (i for i, line in enumerate(lines) if line.startswith("version:")), None
    )
    if version_idx is None or lines[version_idx] == "version: latest":
        return
    assert re.fullmatch(
        r'version: "[^"]+"', lines[version_idx]
    ), "renovate.json5 matches a quoted version"
    if not any(line.startswith("github:") for line in lines):
        return
    match = RENOVATE_LINE.match(lines[version_idx - 1]) if version_idx else None
    assert (
        match
    ), "a pinned GitHub version needs a renovate comment on the line above it"
    repo = next(
        line.split(":", 1)[1].strip()
        for line in lines
        if line.strip().startswith("repo:")
    )
    assert match.group(1) == repo


@needs_chezmoi
def test_script_embeds_every_manifest_and_they_validate():
    installer = load_installer()
    manifests = embedded_manifests()
    assert sorted(m["name"] for m in manifests) == [p.stem for p in MANIFEST_FILES]
    for raw in manifests:
        installer.parse_manifest(raw)


@needs_chezmoi
def test_script_reruns_when_installer_changes():
    digest = hashlib.sha256((SOFTWARE / "installer.py").read_bytes()).hexdigest()
    assert f"# installer: {digest}" in render_script()


@needs_chezmoi
def test_script_points_at_the_source_installer():
    rendered = render_script()
    assert f"sys.path.insert(0, {json.dumps(str(SOFTWARE))})" in rendered


@needs_chezmoi
@pytest.mark.skipif(
    not os.environ.get("DOTFILES_LIVE_INSTALL"),
    reason="downloads and installs every program; set DOTFILES_LIVE_INSTALL=1",
)
def test_every_manifest_installs_on_this_host(tmp_path):
    installer = load_installer()
    host = installer.Platform.detect()
    if host.os == "linux":
        # Brew would cover for a manifest that lacks an apt, snap or github
        # source, hiding the gap on the apt hosts this run stands for.
        assert shutil.which("apt-get") and not shutil.which("brew"), (
            "on Linux the live install test targets apt-based hosts without Homebrew"
        )
    home = tmp_path / "home"
    # A fresh state file makes every program prove it installs. HOME keeps
    # POSIX runs out of the real ~/.local; Windows takes the home from
    # USERPROFILE, left alone because winget, gh and go read it too.
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
    }
    result = subprocess.run(
        [sys.executable, "-"],
        input=render_script(),
        capture_output=True,
        text=True,
        env=env,
        timeout=900,
    )
    assert result.returncode == 0, result.stderr
    state = tmp_path / "state" / "dotfiles" / "software.json"
    installed = set(json.loads(state.read_text()))
    expected = {
        m.name
        for m in map(installer.parse_manifest, embedded_manifests())
        if host.matches(m.platforms)
    }
    assert installed == expected, result.stderr
