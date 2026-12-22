#!/usr/bin/env python3
"""Tests that personal data (git email, SSH hosts) comes from the machine, not
from the repo.

Everything renders through the real chezmoi binary with an empty config, so the
result doesn't depend on the email stored on the machine running the tests.
"""

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
CONFIG_TEMPLATE = REPO_ROOT / ".chezmoi.toml.tmpl"
SSH_CONFIG = REPO_ROOT / "private_dot_ssh/config.tmpl"
GITCONFIG = REPO_ROOT / "dot_gitconfig.tmpl"
ALLOWED_SIGNERS = REPO_ROOT / "private_dot_ssh/git-allowed-signers.tmpl"
EMAIL = "someone@example.com"

pytestmark = pytest.mark.skipif(
    shutil.which("chezmoi") is None, reason="chezmoi binary not installed"
)


@pytest.fixture
def run_template(tmp_path):
    config = tmp_path / "chezmoi.toml"
    config.touch()

    def run(template: Path, *args: str, data: dict | None = None):
        return subprocess.run(
            [
                "chezmoi",
                "--config",
                str(config),
                "--source",
                str(REPO_ROOT),
                "--override-data",
                json.dumps(data or {}),
                "execute-template",
                *args,
            ],
            input=template.read_text(),
            capture_output=True,
            text=True,
        )

    return run


def rendered(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, f"chezmoi execute-template failed: {result.stderr}"
    return result.stdout


def test_init_stores_prompted_email_and_keeps_textconv(run_template):
    config = tomllib.loads(
        rendered(
            run_template(
                CONFIG_TEMPLATE, "--init", "--promptString", f"Git email={EMAIL}"
            )
        )
    )
    assert config == {
        "data": {"email": EMAIL},
        "textconv": [
            {"pattern": "**/*.json", "command": "jq", "args": ["--sort-keys", "."]}
        ],
    }


def test_init_does_not_prompt_again_for_a_stored_email(run_template):
    result = run_template(CONFIG_TEMPLATE, "--init", data={"email": EMAIL})
    assert tomllib.loads(rendered(result))["data"] == {"email": EMAIL}


def test_gitconfig_uses_email_from_data(run_template):
    out = rendered(run_template(GITCONFIG, data={"email": EMAIL}))
    assert f"  email = {EMAIL}\n" in out


@pytest.mark.parametrize("os_name", ["darwin", "linux"])
def test_allowed_signers_use_email_from_data(run_template, os_name):
    data = {"email": EMAIL, "chezmoi": {"os": os_name}}
    lines = rendered(run_template(ALLOWED_SIGNERS, data=data)).splitlines()
    assert lines
    assert all(line.startswith(f"{EMAIL} ") for line in lines)


@pytest.mark.parametrize("template", [GITCONFIG, ALLOWED_SIGNERS], ids=lambda p: p.name)
def test_missing_email_is_an_error(run_template, template):
    result = run_template(template)
    assert result.returncode != 0
    assert 'map has no entry for key "email"' in result.stderr


@pytest.mark.parametrize(
    ("os_name", "options"),
    [
        ("darwin", ["AddKeysToAgent yes", "UseKeychain yes"]),
        ("linux", ["AddKeysToAgent yes"]),
        ("windows", ["AddKeysToAgent yes"]),
    ],
)
def test_ssh_config_only_includes_local_hosts_and_sets_defaults(
    run_template, os_name, options
):
    out = rendered(run_template(SSH_CONFIG, data={"chezmoi": {"os": os_name}}))
    lines = [line.strip() for line in out.splitlines()]
    settings = [line for line in lines if line and not line.startswith("#")]
    assert settings == ["Include ~/.ssh/config.d/*", "Host *", *options]
