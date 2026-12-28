#!/usr/bin/env python3
"""Tests for software/installer.py: manifest validation, source priority and
fallthrough, GitHub asset unpacking, and the state that keeps reruns cheap.

Every external effect (commands, downloads, release lookups) goes through a
FakeEnv, so the tests never touch the network or the host's package managers.
"""

import importlib.util
import io
import os
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

INSTALLER = Path(__file__).parent.parent / "software/installer.py"


def load_installer():
    spec = importlib.util.spec_from_file_location("software_installer", INSTALLER)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


inst = load_installer()
LINUX = inst.Platform(os="linux", arch="amd64")


@dataclass
class FakeEnv:
    home: Path
    platform: object = LINUX
    is_root: bool = False
    tools: set = field(default_factory=set)
    # Command prefix tuple -> exit code (and stdout) for capture().
    responses: dict = field(default_factory=dict)
    # Command prefix tuple -> exit code for execute().
    exec_codes: dict = field(default_factory=dict)
    assets: dict = field(default_factory=dict)
    latest: dict = field(default_factory=dict)
    captured: list = field(default_factory=list)
    executed: list = field(default_factory=list)
    downloads: list = field(default_factory=list)

    def which(self, tool):
        return f"/usr/bin/{tool}" if tool in self.tools else None

    def _match(self, table, cmd, default):
        for prefix, value in table.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return value
        return default

    def capture(self, cmd):
        self.captured.append(cmd)
        value = self._match(self.responses, cmd, 1)
        rc, out = value if isinstance(value, tuple) else (value, "")
        return subprocess.CompletedProcess(cmd, rc, out, "")

    def execute(self, cmd, extra_env=None):
        self.executed.append((cmd, extra_env))
        rc = self._match(self.exec_codes, cmd, 0)
        if rc == 0 and cmd[:2] == ["go", "install"]:
            target = Path(extra_env["GOBIN"]) / inst.go_binary_name(
                cmd[2].split("@")[0]
            )
            target.write_text("built")
        return rc

    def download(self, url, dest):
        self.downloads.append(url)
        if url not in self.assets:
            raise inst.InstallError(f"404 {url}")
        dest.write_bytes(self.assets[url])

    def latest_tag(self, repo):
        if repo not in self.latest:
            raise inst.InstallError(f"no latest for {repo}")
        return self.latest[repo]


def tar_gz(files: dict[str, bytes], symlinks: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return buf.getvalue()


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def manifest(**overrides):
    raw = {
        "name": "tool",
        "version": "1.2.3",
        "github": {
            "repo": "owner/tool",
            "assets": {"linux-amd64": "tool_{version}_linux_amd64.tar.gz"},
            "bin": "tool",
        },
    }
    raw.update(overrides)
    return inst.parse_manifest(raw)


TOOL_URL = "https://github.com/owner/tool/releases/download/v1.2.3/tool_1.2.3_linux_amd64.tar.gz"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    return FakeEnv(home=tmp_path)


def bin_path(env, name):
    return env.home / ".local/bin" / name


# --- manifest validation ----------------------------------------------------


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"version": 1.1}, "quoted string"),
        ({"colour": "red"}, "unknown keys"),
        ({"platforms": ["beos"]}, "platforms"),
        ({"brew": ""}, "non-empty string"),
        (
            {"github": {"repo": "tool", "assets": {"linux-amd64": "x"}, "bin": "x"}},
            "owner/name",
        ),
        (
            {"github": {"repo": "o/t", "assets": {"linux-x64": "x"}, "bin": "x"}},
            "<os>-<arch>",
        ),
        (
            {
                "github": {
                    "repo": "o/t",
                    "assets": {"linux-amd64": "x"},
                    "bin": {"a": "a", "b": "b"},
                }
            },
            "bare binary",
        ),
        (
            {
                "github": {
                    "repo": "o/t",
                    "assets": {"linux-amd64": "x"},
                    "bin": "x",
                    "tree": True,
                }
            },
            "bare binary",
        ),
        ({"version": "latest", "go": "example.com/tool"}, "pinned version"),
        ({"gh-extension": "gh-tool"}, "owner/gh-name"),
        ({"gh-extension": "owner/tool"}, "owner/gh-name"),
    ],
)
def test_parse_manifest_rejects(overrides, message):
    raw = {"name": "tool", "version": "1.0.0", "brew": "tool"}
    raw.update(overrides)
    raw = {k: v for k, v in raw.items() if v is not None}
    with pytest.raises(inst.ManifestError, match=message):
        inst.parse_manifest(raw)


def test_parse_manifest_without_sources_is_rejected():
    with pytest.raises(inst.ManifestError, match="no sources"):
        inst.parse_manifest({"name": "tool"})


def test_parse_manifest_defaults_to_latest_and_expands_bin():
    m = inst.parse_manifest(
        {
            "name": "tool",
            "github": {
                "repo": "o/t",
                "assets": {"linux-amd64": "t.tar.gz"},
                "bin": "t",
            },
        }
    )
    assert m.version is None
    assert m.github.bin == {"t": "t"}
    assert m.github.tag == "v{version}"


@pytest.mark.parametrize(
    "template, tag, expected",
    [
        ("v{version}", "v1.2.3", "1.2.3"),
        ("rust-v{version}", "rust-v0.9.0", "0.9.0"),
        ("v{version}", "nightly", "nightly"),
    ],
)
def test_version_from_tag(template, tag, expected):
    github = inst.GitHub(repo="o/t", assets={}, bin={}, tag=template)
    assert github.version_from_tag(tag) == expected


@pytest.mark.parametrize(
    "package, name",
    [
        ("github.com/o/t/cmd/tool", "tool"),
        ("github.com/o/tool/v5", "tool"),
        ("github.com/o/t/v5/cmd/pinact", "pinact"),
    ],
)
def test_go_binary_name(package, name):
    assert inst.go_binary_name(package) == name


def test_platform_matching():
    wsl = inst.Platform(os="linux", arch="amd64", wsl=True)
    assert LINUX.matches(None)
    assert LINUX.matches(frozenset({"linux"}))
    assert not LINUX.matches(frozenset({"wsl"}))
    assert wsl.matches(frozenset({"wsl"}))
    assert not inst.Platform(os="darwin", arch="arm64").matches(
        frozenset({"linux", "wsl"})
    )


# --- source selection -------------------------------------------------------


def test_official_package_beats_github(env):
    env.tools = {"apt-get", "sudo"}
    record = inst.install_program(manifest(apt="tool"), env, None)
    assert record == inst.Record(source="apt")
    assert env.executed[0][0] == ["sudo", "apt-get", "install", "-y", "tool"]
    assert env.downloads == []
    assert not any(cmd[0] == "apt-cache" for cmd in env.captured)


def test_root_installs_without_sudo(env):
    env.tools = {"apt-get"}
    env.is_root = True
    inst.install_program(manifest(apt="tool"), env, None)
    assert env.executed[0][0][0] == "apt-get"


def test_system_manager_without_root_or_sudo_is_skipped(env):
    env.tools = {"apt-get"}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(apt="tool"), env, None)
    assert record.source == "github"
    assert env.executed == []


def test_package_missing_from_repo_falls_through_to_github(env):
    env.tools = {"dnf", "sudo"}
    env.exec_codes = {("sudo", "dnf", "install"): 1}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(dnf="tool"), env, None)
    assert record.source == "github"


def test_dnf_installs_name_without_a_lookup_first(env):
    env.tools = {"dnf", "sudo"}
    record = inst.install_program(manifest(dnf="kubectl"), env, None)
    assert record == inst.Record(source="dnf")
    assert [cmd for cmd, _ in env.executed] == [
        ["sudo", "dnf", "install", "-y", "kubectl"]
    ]


def test_dnf_installed_check_resolves_names_like_install(env):
    # `kubectl` is no package name, so only dnf's own resolution finds it.
    env.tools = {"dnf", "sudo"}
    env.responses = {("dnf", "-q", "install", "--assumeno", "kubectl"): 0}
    record = inst.install_program(manifest(dnf="kubectl"), env, None)
    assert record == inst.Record(source="dnf")
    assert env.executed == []


# snapd answers `snap list` only while it runs; the more specific installed
# check comes first because responses match by prefix in insertion order.
SNAPD_UP = {("snap", "list", "tool"): 1, ("snap", "list"): 0, ("snap", "info"): 0}


def test_snap_installs_classic_with_sudo(env):
    env.tools = {"snap", "sudo"}
    env.responses = dict(SNAPD_UP)
    record = inst.install_program(manifest(snap="tool"), env, None)
    assert record == inst.Record(source="snap")
    assert [cmd for cmd, _ in env.executed] == [
        ["sudo", "snap", "install", "--classic", "tool"]
    ]
    assert env.downloads == []


def test_snap_without_snapd_running_is_skipped(env):
    env.tools = {"snap", "sudo"}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(snap="tool"), env, None)
    assert record.source == "github"
    assert env.executed == []


def test_snap_missing_from_store_falls_through_without_sudo(env):
    env.tools = {"snap", "sudo"}
    env.responses = {**SNAPD_UP, ("snap", "info"): 1}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(snap="tool"), env, None)
    assert record.source == "github"
    assert env.executed == []


def test_apt_beats_snap(env):
    env.tools = {"apt-get", "snap", "sudo"}
    env.responses = dict(SNAPD_UP)
    record = inst.install_program(manifest(apt="tool", snap="tool"), env, None)
    assert record == inst.Record(source="apt")


def test_snap_beats_brew(env):
    env.tools = {"snap", "brew", "sudo"}
    env.responses = {**SNAPD_UP, ("brew", "info"): 0}
    record = inst.install_program(manifest(snap="tool", brew="tool"), env, None)
    assert record == inst.Record(source="snap")


def test_installed_snap_is_left_to_snapd_refresh(env):
    env.tools = {"snap", "sudo"}
    env.responses = {**SNAPD_UP, ("snap", "list", "tool"): 0}
    record = inst.install_program(manifest(snap="tool"), env, None)
    assert record == inst.Record(source="snap")
    assert env.executed == []


def test_failed_package_install_falls_through(env):
    env.tools = {"brew"}
    env.responses = {("brew", "info"): 0}
    env.exec_codes = {("brew", "install"): 1}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(brew="tool"), env, None)
    assert record.source == "github"


def test_already_installed_package_is_not_reinstalled(env):
    env.tools = {"apt-get", "sudo"}
    env.responses = {("dpkg-query",): (0, "install ok installed")}
    record = inst.install_program(manifest(apt="tool"), env, None)
    assert record == inst.Record(source="apt")
    assert env.executed == []


def test_removed_but_configured_deb_counts_as_not_installed(env):
    env.tools = {"apt-get", "sudo"}
    env.responses = {
        ("dpkg-query",): (0, "deinstall ok config-files"),
    }
    inst.install_program(manifest(apt="tool"), env, None)
    assert env.executed[0][0][-1] == "tool"


def test_github_beats_go(env):
    env.tools = {"go"}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    record = inst.install_program(manifest(go="example.com/tool"), env, None)
    assert record.source == "github"
    assert env.executed == []


def test_go_builds_when_platform_has_no_asset(env):
    env.tools = {"go"}
    env.platform = inst.Platform(os="linux", arch="arm64")
    record = inst.install_program(manifest(go="example.com/x/cmd/tool"), env, None)
    cmd, extra_env = env.executed[0]
    assert cmd == ["go", "install", "example.com/x/cmd/tool@v1.2.3"]
    assert extra_env == {"GOBIN": str(env.home / ".local/bin")}
    assert record == inst.Record(
        source="go", version="1.2.3", files=(str(bin_path(env, "tool")),)
    )


def test_no_usable_source_returns_none(env):
    env.platform = inst.Platform(os="darwin", arch="arm64")
    assert inst.install_program(manifest(brew="tool"), env, None) is None


# --- GitHub releases --------------------------------------------------------


def test_github_tar_member_installed_executable(env):
    env.assets = {TOOL_URL: tar_gz({"./tool": b"binary", "README.md": b"doc"})}
    record = inst.install_program(manifest(), env, None)
    target = bin_path(env, "tool")
    assert target.read_bytes() == b"binary"
    # Windows has no execute bit to check.
    assert os.name == "nt" or target.stat().st_mode & 0o111
    assert record == inst.Record(
        source="github", version="v1.2.3", files=(str(target),)
    )


def test_github_raw_asset(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "tool-Linux"},
            "bin": "tool",
        }
    )
    env.assets = {
        "https://github.com/owner/tool/releases/download/v1.2.3/tool-Linux": b"raw"
    }
    inst.install_program(m, env, None)
    assert bin_path(env, "tool").read_bytes() == b"raw"


def test_github_zip_member(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "tool.zip"},
            "bin": "tool.exe",
        }
    )
    env.assets = {
        "https://github.com/owner/tool/releases/download/v1.2.3/tool.zip": zip_bytes(
            {"tool.exe": b"pe"}
        )
    }
    inst.install_program(m, env, None)
    assert bin_path(env, "tool.exe").read_bytes() == b"pe"


@pytest.mark.parametrize(
    ("version", "asset", "url_asset"),
    [
        ("1.2.3", "tool-v{version}-x86_64.tar.gz", "tool-v1.2.3-x86_64.tar.gz"),
        ("latest", "tool-v{version}-x86_64.tgz", "tool-v1.2.3-x86_64.tgz"),
    ],
)
def test_github_member_under_directory_named_after_asset(
    env, version, asset, url_asset
):
    m = manifest(
        version=version,
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": asset},
            "bin": {"tool": "{asset}/tool"},
        },
    )
    env.latest = {"owner/tool": "v1.2.3"}
    env.assets = {
        f"https://github.com/owner/tool/releases/download/v1.2.3/{url_asset}": tar_gz(
            {"tool-v1.2.3-x86_64/tool": b"binary"}
        )
    }
    assert inst.install_program(m, env, None) is not None
    assert bin_path(env, "tool").read_bytes() == b"binary"


def test_github_missing_member_fails(env):
    env.assets = {TOOL_URL: tar_gz({"other": b"x"})}
    assert inst.install_program(manifest(), env, None) is None
    assert not bin_path(env, "tool").exists()


def test_github_tree_with_latest_tag(env):
    m = manifest(
        version="latest",
        github={
            "repo": "owner/tool",
            "tag": "rust-v{version}",
            "assets": {"linux-amd64": "tool-{version}.tar.gz"},
            "tree": True,
            "bin": {"tool": "bin/tool"},
        },
    )
    env.latest = {"owner/tool": "rust-v2.0.0"}
    url = (
        "https://github.com/owner/tool/releases/download/rust-v2.0.0/tool-2.0.0.tar.gz"
    )
    env.assets = {url: tar_gz({"bin/tool": b"new", "bin/helper": b"h"})}
    tree = env.home / ".local/share/tool"
    tree.mkdir(parents=True)
    (tree / "dropped-file").write_text("old release")

    record = inst.install_program(m, env, None)

    link = bin_path(env, "tool")
    assert link.is_symlink() and link.read_bytes() == b"new"
    assert (tree / "bin/helper").exists()
    assert not (
        tree / "dropped-file"
    ).exists(), "the old tree must be replaced, not merged"
    assert record == inst.Record(
        source="github", version="rust-v2.0.0", files=(str(tree), str(link))
    )
    assert [p.name for p in tree.parent.iterdir()] == [
        "tool"
    ], "staging dirs must be cleaned up"


def test_github_tree_rejects_path_traversal(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "t.tar.gz"},
            "tree": True,
            "bin": {"t": "t"},
        }
    )
    url = "https://github.com/owner/tool/releases/download/v1.2.3/t.tar.gz"
    env.assets = {url: tar_gz({"t": b"x", "../escape": b"x"})}
    assert inst.install_program(m, env, None) is None
    assert not (env.home / ".local/share/escape").exists()
    assert not (env.home / ".local/share/tool").exists()


def test_github_tree_rejects_escaping_symlink(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "t.tar.gz"},
            "tree": True,
            "bin": {"t": "t"},
        }
    )
    url = "https://github.com/owner/tool/releases/download/v1.2.3/t.tar.gz"
    env.assets = {url: tar_gz({"t": b"x"}, symlinks={"link": "../../etc/passwd"})}
    assert inst.install_program(m, env, None) is None


def test_github_tree_accepts_internal_relative_symlink(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "t.tar.gz"},
            "tree": True,
            "bin": {"t": "bin/t"},
        }
    )
    url = "https://github.com/owner/tool/releases/download/v1.2.3/t.tar.gz"
    env.assets = {
        url: tar_gz(
            {"bin/t": b"x", "lib/real": b"r"}, symlinks={"bin/alias": "../lib/real"}
        )
    }
    assert inst.install_program(m, env, None) is not None
    assert (env.home / ".local/share/tool/bin/alias").read_bytes() == b"r"


def test_github_up_to_date_skips_download(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    first = inst.install_program(manifest(), env, None)
    env.downloads.clear()
    assert inst.install_program(manifest(), env, first) == first
    assert env.downloads == []


def test_github_version_bump_reinstalls(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    old = inst.Record(
        source="github", version="v1.0.0", files=(str(bin_path(env, "tool")),)
    )
    bin_path(env, "tool").parent.mkdir(parents=True)
    bin_path(env, "tool").write_bytes(b"old")
    record = inst.install_program(manifest(), env, old)
    assert record.version == "v1.2.3"
    assert bin_path(env, "tool").read_bytes() == b"bin"


def test_github_deleted_file_reinstalls(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    first = inst.install_program(manifest(), env, None)
    bin_path(env, "tool").unlink()
    inst.install_program(manifest(), env, first)
    assert bin_path(env, "tool").exists()


def test_unresolvable_latest_falls_through(env):
    m = manifest(version="latest")
    assert inst.install_program(m, env, None) is None


# --- switching sources ------------------------------------------------------


def test_switch_to_package_removes_github_files(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    github_record = inst.install_program(manifest(), env, None)
    env.tools = {"brew"}
    env.responses = {("brew", "info"): 0}
    record = inst.install_program(manifest(brew="tool"), env, github_record)
    assert record.source == "brew"
    assert not bin_path(
        env, "tool"
    ).exists(), "a stale ~/.local/bin copy would shadow the package"


def test_cleanup_never_leaves_local(env, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.write_text("keep")
    try:
        bogus = inst.Record(source="github", version="v0", files=(str(outside),))
        env.tools = {"brew"}
        env.responses = {("brew", "list"): 0}
        inst.install_program(manifest(brew="tool"), env, bogus)
        assert outside.exists()
    finally:
        outside.unlink()


# --- main -------------------------------------------------------------------


def raw_manifest(**overrides):
    raw = {
        "name": "tool",
        "version": "1.2.3",
        "github": {
            "repo": "owner/tool",
            "assets": {"linux-amd64": "tool_{version}_linux_amd64.tar.gz"},
            "bin": "tool",
        },
    }
    raw.update(overrides)
    return raw


def test_main_persists_state_and_reruns_cheaply(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    assert inst.main([raw_manifest()], env) == 0
    state = inst.load_state(env.home / ".local/state/dotfiles/software.json")
    assert state["tool"].version == "v1.2.3"
    env.downloads.clear()
    assert inst.main([raw_manifest()], env) == 0
    assert env.downloads == []


def test_main_honours_xdg_state_home(env, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    inst.main([raw_manifest()], env)
    assert (tmp_path / "xdg/dotfiles/software.json").exists()


def test_main_skips_other_platforms(env):
    assert inst.main([raw_manifest(platforms=["wsl"])], env) == 0
    assert env.downloads == []


def test_main_reports_failure_but_installs_the_rest(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    broken = raw_manifest(
        name="broken",
        github={"repo": "o/b", "assets": {"linux-amd64": "b.tar.gz"}, "bin": "b"},
    )
    assert inst.main([broken, raw_manifest()], env) == 1
    assert bin_path(env, "tool").exists()


def test_main_rejects_invalid_manifest_before_installing(env):
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    assert inst.main([raw_manifest(), {"name": "bad"}], env) == 2
    assert env.downloads == []


# --- review regressions -----------------------------------------------------


def tree_manifest():
    return manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "t.tar.gz"},
            "tree": True,
            "bin": {"tool": "bin/tool"},
        }
    )


TREE_URL = "https://github.com/owner/tool/releases/download/v1.2.3/t.tar.gz"


def test_tree_with_dangling_bin_link_is_reinstalled(env):
    env.assets = {TREE_URL: tar_gz({"bin/tool": b"x"})}
    first = inst.install_program(tree_manifest(), env, None)
    (env.home / ".local/share/tool/bin/tool").unlink()
    env.downloads.clear()
    inst.install_program(tree_manifest(), env, first)
    assert env.downloads == [TREE_URL]
    assert bin_path(env, "tool").read_bytes() == b"x"


def test_untracked_copy_is_removed_when_package_wins(env):
    # A binary left by the old chezmoi externals, with no state record.
    bin_path(env, "tool").parent.mkdir(parents=True)
    bin_path(env, "tool").write_bytes(b"old external")
    env.tools = {"brew"}
    env.responses = {("brew", "info"): 0}
    record = inst.install_program(manifest(brew="tool"), env, None)
    assert record.source == "brew"
    assert not bin_path(env, "tool").exists()


def test_untracked_tree_is_removed_when_package_already_installed(env):
    tree = env.home / ".local/share/tool"
    tree.mkdir(parents=True)
    bin_path(env, "tool").parent.mkdir(parents=True)
    bin_path(env, "tool").symlink_to(tree / "bin/tool")
    env.tools = {"brew"}
    env.responses = {("brew", "list"): 0}
    m = inst.parse_manifest(
        {
            "name": "tool",
            "brew": "tool",
            "github": {
                "repo": "owner/tool",
                "assets": {"linux-amd64": "t.tar.gz"},
                "tree": True,
                "bin": {"tool": "bin/tool"},
            },
        }
    )
    inst.install_program(m, env, None)
    assert not tree.exists()
    assert not bin_path(env, "tool").is_symlink()


def test_untracked_copy_is_replaced_and_recorded_by_github(env):
    bin_path(env, "tool").parent.mkdir(parents=True)
    bin_path(env, "tool").write_bytes(b"old external")
    env.assets = {TOOL_URL: tar_gz({"tool": b"new"})}
    record = inst.install_program(manifest(), env, None)
    assert bin_path(env, "tool").read_bytes() == b"new"
    assert record.files == (str(bin_path(env, "tool")),)


def test_main_skips_manifest_with_no_source_for_this_machine(env):
    windows_env = FakeEnv(
        home=env.home, platform=inst.Platform(os="windows", arch="amd64")
    )
    assert inst.main([raw_manifest(brew="tool")], windows_env) == 0
    assert windows_env.downloads == []


# --- Windows and taps -------------------------------------------------------


WINDOWS = inst.Platform(os="windows", arch="amd64")


def test_windows_adds_exe_to_command_and_member(env):
    env.platform = WINDOWS
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"windows-amd64": "tool.zip"},
            "bin": "tool",
        }
    )
    url = "https://github.com/owner/tool/releases/download/v1.2.3/tool.zip"
    env.assets = {url: zip_bytes({"tool.exe": b"pe"})}
    record = inst.install_program(m, env, None)
    assert bin_path(env, "tool.exe").read_bytes() == b"pe"
    assert record.files == (str(bin_path(env, "tool.exe")),)


def test_windows_raw_asset_gets_exe(env):
    env.platform = WINDOWS
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"windows-amd64": "tool-win"},
            "bin": "tool",
        }
    )
    env.assets = {
        "https://github.com/owner/tool/releases/download/v1.2.3/tool-win": b"pe"
    }
    inst.install_program(m, env, None)
    assert bin_path(env, "tool.exe").read_bytes() == b"pe"


def test_explicit_exe_on_linux_is_kept(env):
    m = manifest(
        github={
            "repo": "owner/tool",
            "assets": {"linux-amd64": "t.zip"},
            "bin": "tool.exe",
        }
    )
    env.assets = {
        "https://github.com/owner/tool/releases/download/v1.2.3/t.zip": zip_bytes(
            {"tool.exe": b"pe"}
        )
    }
    inst.install_program(m, env, None)
    assert bin_path(env, "tool.exe").exists()


def test_winget_wins_on_windows(env):
    env.platform = WINDOWS
    env.tools = {"winget"}
    env.responses = {("winget", "show"): 0}
    m = manifest(winget="Owner.Tool")
    assert inst.install_program(m, env, None) == inst.Record(source="winget")
    assert env.executed[0][0][:5] == [
        "winget",
        "install",
        "--exact",
        "--id",
        "Owner.Tool",
    ]


def test_tap_qualified_brew_name_installs_without_lookup(env):
    env.tools = {"brew"}
    record = inst.install_program(manifest(brew="owner/tap/tool"), env, None)
    assert record == inst.Record(source="brew")
    assert ["brew", "info", "owner/tap/tool"] not in env.captured
    assert env.executed[0][0] == ["brew", "install", "owner/tap/tool"]


# --- gh extensions ----------------------------------------------------------

GH_LIST = "gh other\towner/gh-other\tv1.0.0\ngh tool\tOwner/GH-Tool\t0a1b2c3d\n"


def extension_manifest():
    return inst.parse_manifest({"name": "gh-tool", "gh-extension": "owner/gh-tool"})


def test_gh_extension_installs_when_logged_in(env):
    env.tools = {"gh"}
    env.responses = {("gh", "auth", "token"): 0, ("gh", "extension", "list"): 0}
    record = inst.install_program(extension_manifest(), env, None)
    assert record == inst.Record(source="gh-extension")
    assert env.executed[0][0] == ["gh", "extension", "install", "owner/gh-tool"]
    assert ["gh", "auth", "token", "--hostname", "github.com"] in env.captured


def test_listed_gh_extension_is_not_reinstalled(env):
    env.tools = {"gh"}
    env.responses = {
        ("gh", "auth", "token"): 0,
        ("gh", "extension", "list"): (0, GH_LIST),
    }
    record = inst.install_program(extension_manifest(), env, None)
    assert record == inst.Record(source="gh-extension")
    assert [cmd for cmd, _ in env.executed] == [
        ["gh", "extension", "upgrade", "owner/gh-tool"]
    ]


def test_gh_extension_with_same_command_name_from_other_owner_is_not_ours(env):
    env.tools = {"gh"}
    env.responses = {
        ("gh", "auth", "token"): 0,
        ("gh", "extension", "list"): (0, "gh tool\tsomeone/gh-tool\tv1\n"),
    }
    inst.install_program(extension_manifest(), env, None)
    assert env.executed[0][0][:3] == ["gh", "extension", "install"]


def test_gh_extension_is_skipped_until_gh_is_logged_in(env):
    env.tools = {"gh"}
    env.responses = {("gh", "auth", "token"): 1}
    assert inst.main([{"name": "gh-tool", "gh-extension": "owner/gh-tool"}], env) == 0
    assert env.executed == []
    assert not inst.state_path(env).exists()


def test_failed_gh_extension_install_fails_the_run(env):
    env.tools = {"gh"}
    env.responses = {("gh", "auth", "token"): 0, ("gh", "extension", "list"): 0}
    env.exec_codes = {("gh", "extension", "install"): 1}
    assert inst.main([{"name": "gh-tool", "gh-extension": "owner/gh-tool"}], env) == 1


def test_installed_package_is_reported_as_installed_not_up_to_date(env, capsys):
    env.tools = {"brew"}
    env.responses = {("brew", "list"): 0}
    inst.install_program(manifest(brew="tool"), env, None)
    assert "tool: already installed (brew)" in capsys.readouterr().err


def test_current_github_install_is_reported_up_to_date(env, capsys):
    previous = inst.Record(
        source="github", version="v1.2.3", files=(str(bin_path(env, "tool")),)
    )
    bin_path(env, "tool").parent.mkdir(parents=True)
    bin_path(env, "tool").write_text("bin")
    inst.install_program(manifest(), env, previous)
    assert "tool: up to date (github v1.2.3)" in capsys.readouterr().err


# --- upgrades ---------------------------------------------------------------


def test_installed_brew_package_is_upgraded_not_reinstalled(env):
    env.tools = {"brew"}
    env.responses = {("brew", "list"): 0}
    record = inst.install_program(manifest(brew="owner/tap/tool"), env, None)
    assert record == inst.Record(source="brew")
    assert [cmd for cmd, _ in env.executed] == [["brew", "upgrade", "owner/tap/tool"]]


def test_installed_winget_package_is_upgraded(env):
    env.platform = WINDOWS
    env.tools = {"winget"}
    env.responses = {("winget", "list"): 0}
    record = inst.install_program(manifest(winget="Owner.Tool"), env, None)
    assert record == inst.Record(source="winget")
    assert [cmd[:5] for cmd, _ in env.executed] == [
        ["winget", "upgrade", "--exact", "--id", "Owner.Tool"]
    ]


@pytest.mark.parametrize("code", [0x8A15002B, 0x8A15002B - (1 << 32)])
def test_winget_no_applicable_upgrade_is_not_a_failure(env, capsys, code):
    env.platform = WINDOWS
    env.tools = {"winget"}
    env.responses = {("winget", "list"): 0}
    env.exec_codes = {("winget", "upgrade"): code}
    inst.install_program(manifest(winget="Owner.Tool"), env, None)
    assert "upgrade failed" not in capsys.readouterr().err


def test_system_packages_are_not_upgraded(env):
    env.tools = {"apt-get", "sudo"}
    env.responses = {("dpkg-query",): (0, "install ok installed")}
    inst.install_program(manifest(apt="tool"), env, None)
    assert env.executed == []


def test_fresh_package_install_is_not_followed_by_upgrade(env):
    env.tools = {"brew"}
    env.responses = {("brew", "info"): 0}
    inst.install_program(manifest(brew="tool"), env, None)
    assert [cmd for cmd, _ in env.executed] == [["brew", "install", "tool"]]


def test_failed_upgrade_keeps_the_installed_package(env, capsys):
    # The program still works, and the daily rerun retries the upgrade, so
    # neither falling through to github nor failing the run is warranted.
    env.tools = {"brew"}
    env.responses = {("brew", "list"): 0}
    env.exec_codes = {("brew", "upgrade"): 1}
    env.assets = {TOOL_URL: tar_gz({"tool": b"bin"})}
    assert inst.main([raw_manifest(brew="tool")], env) == 0
    assert inst.load_state(inst.state_path(env))["tool"] == inst.Record(source="brew")
    assert env.downloads == []
    assert "tool: brew upgrade tool failed" in capsys.readouterr().err
