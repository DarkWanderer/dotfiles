"""Installs the programs described by the software/*.yaml manifests.

The stdlib has no YAML parser, so chezmoi converts the manifests to JSON in
run_onchange_after_install-software.py.tmpl and hands the parsed list to
main(). Each program is installed from the first source in PRIORITY that the
manifest lists and this machine can use; a source that fails falls through to
the next one. See docs/reference/software-manifests.md for the schema.
"""

from __future__ import annotations

import json
import os
import platform as platform_module
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from collections.abc import Callable, Iterator
from typing import Any, Protocol

# Official package sources beat upstream release binaries, which beat source
# builds. Distro managers come before brew so a Linux machine with Homebrew
# still prefers the system package.
PRIORITY = ("apt", "dnf", "snap", "brew", "winget", "gh-extension", "github", "go")
PACKAGE_SOURCES = ("apt", "dnf", "snap", "brew", "winget", "gh-extension")
PLATFORMS = frozenset({"linux", "darwin", "windows", "wsl"})
ASSET_KEY = re.compile(r"^(linux|darwin|windows)-(amd64|arm64)$")
MANIFEST_KEYS = frozenset(
    {"name", "version", "platforms", "github", "go", *PACKAGE_SOURCES}
)
GITHUB_KEYS = frozenset({"repo", "tag", "assets", "bin", "tree"})
ARCHIVE_SUFFIXES = {
    ".tar.gz": "tar:gz",
    ".tgz": "tar:gz",
    ".tar.xz": "tar:xz",
    ".tar.bz2": "tar:bz2",
    ".tar.zst": "tar:zst",
    ".tzst": "tar:zst",
    ".zip": "zip",
}


class ManifestError(ValueError):
    pass


class InstallError(RuntimeError):
    pass


def archive_kind(asset: str) -> str:
    return next(
        (kind for suffix, kind in ARCHIVE_SUFFIXES.items() if asset.endswith(suffix)),
        "raw",
    )


def archive_stem(asset: str) -> str:
    return next(
        (asset.removesuffix(s) for s in ARCHIVE_SUFFIXES if asset.endswith(s)), asset
    )


@dataclass(frozen=True)
class GitHub:
    repo: str
    assets: dict[str, str]
    # Command name -> path of the binary inside the archive (unused for raw
    # assets). `{asset}` in a path expands to the asset name without its archive
    # suffix, since some archives nest everything in a directory of that name.
    bin: dict[str, str]
    tag: str = "v{version}"
    # Unpack the whole archive into ~/.local/share/<name> and symlink `bin` into
    # ~/.local/bin, for programs that ship more than a lone binary.
    tree: bool = False

    def version_from_tag(self, tag: str) -> str:
        prefix, _, suffix = self.tag.partition("{version}")
        inner = tag[len(prefix) : len(tag) - len(suffix)]
        return (
            inner if inner and tag.startswith(prefix) and tag.endswith(suffix) else tag
        )


@dataclass(frozen=True)
class Manifest:
    name: str
    # None tracks the latest release.
    version: str | None
    # None means every platform.
    platforms: frozenset[str] | None
    packages: dict[str, str]
    github: GitHub | None
    go: str | None


def _str(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ManifestError(f"{what} must be a non-empty string, got {value!r}")
    return value


def _str_map(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise ManifestError(f"{what} must be a non-empty mapping")
    return {_str(k, f"{what} key"): _str(v, f"{what}[{k}]") for k, v in value.items()}


def _unknown_keys(raw: dict, allowed: frozenset[str], what: str) -> None:
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ManifestError(f"{what}: unknown keys {unknown}")


def parse_github(raw: Any, name: str) -> GitHub:
    if not isinstance(raw, dict):
        raise ManifestError(f"{name}: github must be a mapping")
    _unknown_keys(raw, GITHUB_KEYS, f"{name}: github")
    repo = _str(raw.get("repo"), f"{name}: github.repo")
    if repo.count("/") != 1:
        raise ManifestError(f"{name}: github.repo must be owner/name, got {repo!r}")
    assets = _str_map(raw.get("assets"), f"{name}: github.assets")
    bad_keys = sorted(k for k in assets if not ASSET_KEY.match(k))
    if bad_keys:
        raise ManifestError(
            f"{name}: github.assets keys must be <os>-<arch> like linux-amd64, got {bad_keys}"
        )
    raw_bin = raw.get("bin")
    bin_map = (
        {raw_bin: raw_bin}
        if isinstance(raw_bin, str) and raw_bin
        else _str_map(raw_bin, f"{name}: github.bin")
    )
    tag = _str(raw.get("tag", "v{version}"), f"{name}: github.tag")
    tree = raw.get("tree", False)
    if not isinstance(tree, bool):
        raise ManifestError(f"{name}: github.tree must be a boolean")
    for key, asset in assets.items():
        is_raw = archive_kind(asset) == "raw"
        if is_raw and (tree or len(bin_map) != 1):
            raise ManifestError(
                f"{name}: {key} asset {asset!r} is a bare binary, so it needs exactly one bin and no tree"
            )
    return GitHub(repo=repo, assets=assets, bin=bin_map, tag=tag, tree=tree)


def parse_manifest(raw: Any) -> Manifest:
    if not isinstance(raw, dict):
        raise ManifestError(f"manifest must be a mapping, got {type(raw).__name__}")
    name = _str(raw.get("name"), "name")
    _unknown_keys(raw, MANIFEST_KEYS, name)

    version = raw.get("version", "latest")
    if not isinstance(version, str) or not version:
        # YAML reads an unquoted 1.10 as the float 1.1.
        raise ManifestError(f"{name}: version must be a quoted string, got {version!r}")

    platforms = raw.get("platforms")
    if platforms is not None:
        if (
            not isinstance(platforms, list)
            or not platforms
            or not set(platforms) <= PLATFORMS
        ):
            raise ManifestError(
                f"{name}: platforms must be a non-empty list drawn from {sorted(PLATFORMS)}"
            )
        platforms = frozenset(platforms)

    packages = {
        src: _str(raw[src], f"{name}: {src}") for src in PACKAGE_SOURCES if src in raw
    }
    github = parse_github(raw["github"], name) if "github" in raw else None
    go = _str(raw["go"], f"{name}: go") if "go" in raw else None
    extension = packages.get("gh-extension")
    if extension is not None and not re.fullmatch(r"[^/]+/gh-[^/]+", extension):
        # gh refuses repositories whose name lacks the gh- prefix.
        raise ManifestError(
            f"{name}: gh-extension must be owner/gh-name, got {extension!r}"
        )

    pinned = None if version == "latest" else version
    if go and pinned is None:
        # Nothing cheap tells whether a source build is behind latest, so it
        # would either never update or rebuild on every run.
        raise ManifestError(f"{name}: a go source needs a pinned version")
    if not (packages or github or go):
        raise ManifestError(f"{name}: no sources")
    return Manifest(
        name=name,
        version=pinned,
        platforms=platforms,
        packages=packages,
        github=github,
        go=go,
    )


@dataclass(frozen=True)
class Platform:
    os: str
    arch: str
    wsl: bool = False

    @property
    def key(self) -> str:
        return f"{self.os}-{self.arch}"

    def matches(self, platforms: frozenset[str] | None) -> bool:
        return (
            platforms is None
            or self.os in platforms
            or (self.wsl and "wsl" in platforms)
        )

    @staticmethod
    def detect() -> Platform:
        system = platform_module.system().lower()
        machine = platform_module.machine().lower()
        arch = {
            "x86_64": "amd64",
            "amd64": "amd64",
            "aarch64": "arm64",
            "arm64": "arm64",
        }.get(machine, machine)
        wsl = False
        if system == "linux":
            try:
                wsl = (
                    "microsoft"
                    in Path("/proc/sys/kernel/osrelease").read_text().lower()
                )
            except OSError:
                pass
        return Platform(os=system, arch=arch, wsl=wsl)


@dataclass(frozen=True)
class Record:
    """What the installer last put on this machine for one program."""

    source: str
    version: str | None = None
    # Paths this installer created, removed when a later run switches source.
    files: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {
            "source": self.source,
            "version": self.version,
            "files": list(self.files),
        }

    @staticmethod
    def from_json(raw: dict) -> Record:
        return Record(
            source=raw["source"],
            version=raw.get("version"),
            files=tuple(raw.get("files", ())),
        )


class Env(Protocol):
    platform: Platform
    home: Path
    is_root: bool

    def which(self, tool: str) -> str | None: ...
    def capture(self, cmd: list[str]) -> subprocess.CompletedProcess[str]: ...
    def execute(
        self, cmd: list[str], extra_env: dict[str, str] | None = None
    ) -> int: ...
    def download(self, url: str, dest: Path) -> None: ...
    def latest_tag(self, repo: str) -> str: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass
class SystemEnv:
    platform: Platform = field(default_factory=Platform.detect)
    home: Path = field(default_factory=Path.home)
    is_root: bool = field(
        default_factory=lambda: hasattr(os, "geteuid") and os.geteuid() == 0
    )

    def which(self, tool: str) -> str | None:
        return shutil.which(tool)

    def capture(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except OSError as e:
            return subprocess.CompletedProcess(cmd, 127, "", str(e))

    def execute(self, cmd: list[str], extra_env: dict[str, str] | None = None) -> int:
        print(f"  $ {' '.join(cmd)}", file=sys.stderr, flush=True)
        try:
            return subprocess.run(
                cmd, env={**os.environ, **(extra_env or {})}, check=False
            ).returncode
        except OSError as e:
            print(f"  {e}", file=sys.stderr)
            return 127

    def download(self, url: str, dest: Path) -> None:
        request = urllib.request.Request(
            url, headers={"User-Agent": "dotfiles-installer"}
        )
        try:
            with (
                urllib.request.urlopen(request, timeout=60) as response,
                dest.open("wb") as out,
            ):
                shutil.copyfileobj(response, out)
        except (urllib.error.URLError, OSError) as e:
            raise InstallError(f"download {url}: {e}") from e

    def latest_tag(self, repo: str) -> str:
        # The releases/latest page redirects to .../tag/<tag>; reading the
        # Location header avoids the API's unauthenticated rate limit.
        url = f"https://github.com/{repo}/releases/latest"
        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "dotfiles-installer"}
        )
        try:
            with opener.open(request, timeout=30) as response:
                location = response.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            location = (
                e.headers.get("Location", "")
                if e.code in (301, 302, 303, 307, 308)
                else ""
            )
            if not location:
                raise InstallError(
                    f"resolve latest release of {repo}: HTTP {e.code}"
                ) from e
        except (urllib.error.URLError, OSError) as e:
            raise InstallError(f"resolve latest release of {repo}: {e}") from e
        _, sep, tag = location.partition("/releases/tag/")
        if not sep or not tag:
            raise InstallError(
                f"resolve latest release of {repo}: unexpected redirect {location!r}"
            )
        return urllib.parse.unquote(tag)


def local_dir(env: Env, *parts: str) -> Path:
    return env.home.joinpath(".local", *parts)


def exe_name(env: Env, command: str) -> str:
    return (
        f"{command}.exe"
        if env.platform.os == "windows" and not command.endswith(".exe")
        else command
    )


def platform_bins(github: GitHub, env: Env) -> dict[str, str]:
    """Maps installed file name -> archive member, adding .exe on Windows.

    One `bin` mapping then serves every platform's asset.
    """
    return {
        exe_name(env, cmd): exe_name(env, member) for cmd, member in github.bin.items()
    }


# --- package managers -------------------------------------------------------


@dataclass(frozen=True)
class PackageManager:
    tool: str
    needs_root: bool
    # A lookup run before installing, so a package the repository lacks
    # fails without a sudo prompt. None when a failed install says as much,
    # or when the lookup would resolve names differently from the install.
    available: Callable[[str], list[str] | None]
    install: Callable[[str], list[str]]
    installed: Callable[[str], list[str]]
    # Called with (package, stdout). dpkg-query exits 0 for
    # removed-but-configured packages, so its status text is checked too.
    installed_output: Callable[[str, str], bool] = lambda _pkg, _out: True
    # A command that must succeed for the manager to be usable at all.
    ready: tuple[str, ...] | None = None
    # Brings an installed package to the manager's newest release. None for
    # apt and dnf: upgrading those needs sudo and a package index refresh,
    # which the system's own update routine already does.
    upgrade: Callable[[str], list[str]] | None = None
    # Exit codes (as unsigned 32-bit values) meaning "nothing to upgrade".
    upgrade_noop_codes: frozenset[int] = frozenset()


def _gh_extension_listed(repo: str, out: str) -> bool:
    # `gh extension list` prints "gh <name>\t<owner/repo>\t<version>" per line
    # when not on a terminal; GitHub repository names are case-insensitive.
    return any(
        len(cols) > 1 and cols[1].lower() == repo.lower()
        for cols in (line.split("\t") for line in out.splitlines())
    )


PACKAGE_MANAGERS: dict[str, PackageManager] = {
    "apt": PackageManager(
        tool="apt-get",
        needs_root=True,
        available=lambda _p: None,
        install=lambda p: ["apt-get", "install", "-y", p],
        installed=lambda p: ["dpkg-query", "-W", "-f=${Status}", p],
        installed_output=lambda _pkg, out: out.strip().endswith("ok installed"),
    ),
    "dnf": PackageManager(
        tool="dnf",
        needs_root=True,
        # dnf resolves a name through provides and /usr/bin, so `kubectl`
        # installs kubernetes1.NN-client; `dnf info` and `rpm -q` match
        # package names only.
        available=lambda _p: None,
        install=lambda p: ["dnf", "install", "-y", p],
        # Needs no root, and exits 0 only when there is nothing to install.
        installed=lambda p: ["dnf", "-q", "install", "--assumeno", p],
    ),
    "snap": PackageManager(
        tool="snap",
        needs_root=True,
        # Snap names are exact, so the store lookup cannot reject a name the
        # install would accept; it spares a sudo prompt for a missing snap.
        available=lambda p: ["snap", "info", p],
        # Classic snaps such as kubectl refuse to install without --classic;
        # snapd ignores the flag for strictly confined ones.
        install=lambda p: ["snap", "install", "--classic", p],
        installed=lambda p: ["snap", "list", p],
        # Containers and WSL often ship the snap command without a running
        # snapd; `snap list` needs the daemon, so skip rather than fail there.
        # No upgrade: snapd refreshes installed snaps on its own.
        ready=("snap", "list"),
    ),
    "brew": PackageManager(
        tool="brew",
        needs_root=False,
        # `brew install owner/tap/name` taps on its own; `brew info` on an
        # untapped name only reports it missing.
        available=lambda p: None if p.count("/") == 2 else ["brew", "info", p],
        install=lambda p: ["brew", "install", p],
        installed=lambda p: ["brew", "list", p],
        upgrade=lambda p: ["brew", "upgrade", p],
    ),
    "winget": PackageManager(
        tool="winget",
        needs_root=False,
        available=lambda p: [
            "winget",
            "show",
            "--exact",
            "--id",
            p,
            "--accept-source-agreements",
        ],
        install=lambda p: [
            "winget",
            "install",
            "--exact",
            "--id",
            p,
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        installed=lambda p: [
            "winget",
            "list",
            "--exact",
            "--id",
            p,
            "--accept-source-agreements",
        ],
        upgrade=lambda p: [
            "winget",
            "upgrade",
            "--exact",
            "--id",
            p,
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        # APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE: already the newest.
        upgrade_noop_codes=frozenset({0x8A15002B}),
    ),
    "gh-extension": PackageManager(
        tool="gh",
        needs_root=False,
        # `gh extension install` reports a missing repository itself.
        available=lambda _p: None,
        install=lambda p: ["gh", "extension", "install", p],
        installed=lambda _p: ["gh", "extension", "list"],
        installed_output=_gh_extension_listed,
        # gh strips the owner and gh- prefix to find the installed extension.
        upgrade=lambda p: ["gh", "extension", "upgrade", p],
        # Both install and list refuse to run without a login. Skipping rather
        # than failing keeps a fresh machine's apply green until `gh auth login`.
        # Scoped to the account installs use (`gh auth status` also fails on
        # stale inactive accounts), offline, and older than `auth status
        # --active`. A stale active token then fails the install loudly.
        # The token lands only in captured stdout, which is discarded.
        ready=("gh", "auth", "token", "--hostname", "github.com"),
    ),
}


class Candidate(Protocol):
    source: str

    def is_current(self, previous: Record | None) -> Record | None: ...
    def install(self) -> Record: ...


@dataclass
class PackageCandidate:
    source: str
    package: str
    manager: PackageManager
    env: Env
    privilege: list[str]

    def is_current(self, previous: Record | None) -> Record | None:
        result = self.env.capture(self.manager.installed(self.package))
        if result.returncode == 0 and self.manager.installed_output(
            self.package, result.stdout
        ):
            return Record(source=self.source)
        return None

    def install(self) -> Record:
        query = self.manager.available(self.package)
        if query is not None and self.env.capture(query).returncode != 0:
            raise InstallError(f"{self.source} has no package {self.package!r}")
        if self.env.execute(self.privilege + self.manager.install(self.package)) != 0:
            raise InstallError(f"{self.source} install {self.package} failed")
        return Record(source=self.source)

    def upgrade(self) -> None:
        if self.manager.upgrade is None:
            return
        rc = self.env.execute(self.privilege + self.manager.upgrade(self.package))
        # Masked because a Windows exit code may arrive signed or unsigned.
        if rc != 0 and (rc & 0xFFFFFFFF) not in self.manager.upgrade_noop_codes:
            raise InstallError(f"{self.source} upgrade {self.package} failed")


def package_candidate(
    source: str, manifest: Manifest, env: Env
) -> PackageCandidate | None:
    package = manifest.packages.get(source)
    manager = PACKAGE_MANAGERS[source]
    if package is None or env.which(manager.tool) is None:
        return None
    privilege: list[str] = []
    if manager.needs_root and not env.is_root:
        if env.which("sudo") is None:
            return None
        privilege = ["sudo"]
    if manager.ready and env.capture(list(manager.ready)).returncode != 0:
        return None
    return PackageCandidate(source, package, manager, env, privilege)


# --- GitHub releases --------------------------------------------------------


def _safe_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        raise InstallError(f"archive member escapes its directory: {name!r}")
    return PurePosixPath(*(p for p in path.parts if p != "."))


def _open_tar(archive: Path, kind: str, env: Env, scratch: Path) -> tarfile.TarFile:
    compression = kind.split(":", 1)[1]
    if compression != "zst":
        return tarfile.open(archive, f"r:{compression}")
    try:
        return tarfile.open(archive, "r:zst")
    except tarfile.CompressionError:
        pass  # Python before 3.14 has no zstd support
    if env.which("zstd") is None:
        raise InstallError("a .tar.zst asset needs Python 3.14+ or the zstd tool")
    tar_path = scratch / "asset.tar"
    if env.execute(["zstd", "-q", "-d", "-f", "-o", str(tar_path), str(archive)]) != 0:
        raise InstallError(f"zstd could not decompress {archive.name}")
    return tarfile.open(tar_path, "r:")


def _check_tar_members(tar: tarfile.TarFile) -> None:
    for member in tar.getmembers():
        _safe_member(member.name)
        if member.issym() or member.islnk():
            # Symlink targets are relative to the link's directory, hardlink
            # targets to the archive root.
            base = posixpath.dirname(member.name) if member.issym() else ""
            target = posixpath.normpath(
                posixpath.join(base, member.linkname.replace("\\", "/"))
            )
            if posixpath.isabs(target) or target == ".." or target.startswith("../"):
                raise InstallError(
                    f"archive link escapes its directory: {member.name!r} -> {member.linkname!r}"
                )


def extract_tree(archive: Path, kind: str, dest: Path, env: Env, scratch: Path) -> None:
    if kind == "zip":
        with zipfile.ZipFile(archive) as zf:
            for name in zf.namelist():
                _safe_member(name)
            zf.extractall(dest)
        return
    with _open_tar(archive, kind, env, scratch) as tar:
        _check_tar_members(tar)
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)


def extract_member(
    archive: Path, kind: str, member: str, env: Env, scratch: Path
) -> bytes:
    wanted = _safe_member(member)
    if kind == "zip":
        with zipfile.ZipFile(archive) as zf:
            names = {_safe_member(n): n for n in zf.namelist()}
            if wanted not in names:
                raise InstallError(f"{archive.name} has no {member!r}")
            return zf.read(names[wanted])
    with _open_tar(archive, kind, env, scratch) as tar:
        for info in tar.getmembers():
            if info.isfile() and _safe_member(info.name) == wanted:
                handle = tar.extractfile(info)
                assert handle is not None  # isfile() guarantees a file object
                return handle.read()
    raise InstallError(f"{archive.name} has no {member!r}")


def _write_executable(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    tmp.chmod(0o755)
    # Rename rather than write in place: overwriting a running binary fails
    # with ETXTBSY on Linux.
    os.replace(tmp, path)


def _replace_symlink(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f".{link.name}.tmp")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, link)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


@dataclass
class GitHubCandidate:
    manifest: Manifest
    github: GitHub
    asset_template: str
    env: Env
    source: str = "github"
    _tag: str | None = None

    def tag(self) -> str:
        if self._tag is None:
            version = self.manifest.version
            self._tag = (
                self.github.tag.format(version=version)
                if version
                else self.env.latest_tag(self.github.repo)
            )
        return self._tag

    def is_current(self, previous: Record | None) -> Record | None:
        if previous is None or previous.source != self.source or not previous.files:
            return None
        # exists() follows symlinks, so a link into a damaged tree counts as missing.
        if not all(Path(f).exists() for f in previous.files):
            return None
        return previous if previous.version == self.tag() else None

    def install(self) -> Record:
        tag = self.tag()
        asset = self.asset_template.format(version=self.github.version_from_tag(tag))
        url = f"https://github.com/{self.github.repo}/releases/download/{tag}/{asset}"
        kind = archive_kind(asset)
        bins = {
            command: member.format(asset=archive_stem(asset))
            for command, member in platform_bins(self.github, self.env).items()
        }
        bin_dir = local_dir(self.env, "bin")
        with tempfile.TemporaryDirectory(prefix="dotfiles-install-") as tmp:
            scratch = Path(tmp)
            archive = scratch / "asset"
            print(f"  downloading {url}", file=sys.stderr, flush=True)
            self.env.download(url, archive)
            try:
                files = self._place(archive, kind, scratch, bin_dir, bins)
            except (tarfile.TarError, zipfile.BadZipFile, OSError) as e:
                raise InstallError(f"unpack {asset}: {e}") from e
        return Record(
            source=self.source, version=tag, files=tuple(str(f) for f in files)
        )

    def _place(
        self,
        archive: Path,
        kind: str,
        scratch: Path,
        bin_dir: Path,
        bins: dict[str, str],
    ) -> list[Path]:
        if kind == "raw":
            (command,) = bins
            target = bin_dir / command
            _write_executable(target, archive.read_bytes())
            return [target]
        if not self.github.tree:
            targets = []
            for command, member in bins.items():
                target = bin_dir / command
                _write_executable(
                    target, extract_member(archive, kind, member, self.env, scratch)
                )
                targets.append(target)
            return targets

        share = local_dir(self.env, "share")
        share.mkdir(parents=True, exist_ok=True)
        dest = share / self.manifest.name
        staging = Path(
            tempfile.mkdtemp(prefix=f".{self.manifest.name}.new-", dir=share)
        )
        try:
            extract_tree(archive, kind, staging, self.env, scratch)
            missing = [
                m for m in bins.values() if not (staging / _safe_member(m)).is_file()
            ]
            if missing:
                raise InstallError(f"archive has no {missing}")
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        # Swap directories rather than unpack over the old tree, which would
        # leave files a newer release dropped.
        if dest.exists() or dest.is_symlink():
            old = Path(
                tempfile.mkdtemp(prefix=f".{self.manifest.name}.old-", dir=share)
            )
            os.replace(dest, old / "tree")
            os.replace(staging, dest)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.replace(staging, dest)
        links = []
        for command, member in bins.items():
            link = bin_dir / command
            _replace_symlink(link, dest / _safe_member(member))
            links.append(link)
        return [dest, *links]


def github_candidate(manifest: Manifest, env: Env) -> GitHubCandidate | None:
    github = manifest.github
    if github is None or env.platform.key not in github.assets:
        return None
    return GitHubCandidate(manifest, github, github.assets[env.platform.key], env)


# --- source builds ----------------------------------------------------------


def go_binary_name(package: str) -> str:
    parts = package.rstrip("/").split("/")
    # A major-version suffix (module/v5) is not the binary's name.
    if len(parts) > 1 and re.fullmatch(r"v\d+", parts[-1]):
        return parts[-2]
    return parts[-1]


@dataclass
class GoCandidate:
    package: str
    version: str
    env: Env
    source: str = "go"

    def target(self) -> Path:
        return local_dir(self.env, "bin") / exe_name(
            self.env, go_binary_name(self.package)
        )

    def is_current(self, previous: Record | None) -> Record | None:
        if (
            previous
            and previous.source == self.source
            and previous.version == self.version
            and self.target().exists()
        ):
            return previous
        return None

    def install(self) -> Record:
        bin_dir = local_dir(self.env, "bin")
        bin_dir.mkdir(parents=True, exist_ok=True)
        cmd = ["go", "install", f"{self.package}@v{self.version}"]
        if self.env.execute(cmd, extra_env={"GOBIN": str(bin_dir)}) != 0:
            raise InstallError(f"go install {self.package} failed")
        return Record(
            source=self.source, version=self.version, files=(str(self.target()),)
        )


def go_candidate(manifest: Manifest, env: Env) -> GoCandidate | None:
    if manifest.go is None or manifest.version is None or env.which("go") is None:
        return None
    return GoCandidate(manifest.go, manifest.version, env)


# --- orchestration ----------------------------------------------------------


def candidates(manifest: Manifest, env: Env) -> Iterator[Candidate]:
    for source in PRIORITY:
        if source in PACKAGE_SOURCES:
            candidate: Candidate | None = package_candidate(source, manifest, env)
        elif source == "github":
            candidate = github_candidate(manifest, env)
        else:
            candidate = go_candidate(manifest, env)
        if candidate is not None:
            yield candidate


def _cleanup(previous: Record | None, current: Record, env: Env) -> None:
    if previous is None:
        return
    root = local_dir(env)
    for stale in set(previous.files) - set(current.files):
        path = Path(stale)
        # Never delete outside ~/.local, whatever the state file says.
        if root in path.parents:
            _remove(path)


def adopted_record(manifest: Manifest, env: Env) -> Record | None:
    """Claims the files a GitHub install would own that already exist.

    Programs installed before the state file existed (by chezmoi externals or
    by hand) have no record, so without this a switch to a package source
    would leave their ~/.local/bin copies shadowing it.
    """
    github = manifest.github
    if github is None:
        return None
    paths = [local_dir(env, "bin") / command for command in platform_bins(github, env)]
    if github.tree:
        paths.append(local_dir(env, "share", manifest.name))
    existing = tuple(str(p) for p in paths if p.exists() or p.is_symlink())
    return Record(source="untracked", files=existing) if existing else None


def install_program(
    manifest: Manifest, env: Env, previous: Record | None
) -> Record | None:
    """Returns the new record, or None if no source worked."""
    if previous is None:
        previous = adopted_record(manifest, env)
    failures = []
    for candidate in candidates(manifest, env):
        try:
            record = candidate.is_current(previous)
            if record is not None:
                # Package managers only report presence; nothing compares
                # their version, so "up to date" would overclaim.
                status = (
                    "already installed"
                    if record.source in PACKAGE_SOURCES
                    else "up to date"
                )
                print(
                    f"{manifest.name}: {status} ({_describe(record)})",
                    file=sys.stderr,
                    flush=True,
                )
                if isinstance(candidate, PackageCandidate):
                    _upgrade(manifest, candidate)
            else:
                print(
                    f"{manifest.name}: installing from {candidate.source}",
                    file=sys.stderr,
                    flush=True,
                )
                record = candidate.install()
                print(
                    f"{manifest.name}: installed ({_describe(record)})", file=sys.stderr
                )
        except InstallError as e:
            failures.append(f"{candidate.source}: {e}")
            print(f"{manifest.name}: {candidate.source} failed: {e}", file=sys.stderr)
            continue
        _cleanup(previous, record, env)
        return record
    print(f"{manifest.name}: NOT INSTALLED ({'; '.join(failures)})", file=sys.stderr)
    return None


def _upgrade(manifest: Manifest, candidate: PackageCandidate) -> None:
    try:
        candidate.upgrade()
    except InstallError as e:
        # A warning, not a failure: the installed version still works, and
        # the daily rerun retries the upgrade.
        print(
            f"{manifest.name}: {e}, keeping the installed version",
            file=sys.stderr,
        )


def _describe(record: Record) -> str:
    return f"{record.source} {record.version}" if record.version else record.source


def state_path(env: Env) -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(local_dir(env, "state"))
    return Path(base) / "dotfiles" / "software.json"


def load_state(path: Path) -> dict[str, Record]:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"ignoring unreadable {path}: {e}", file=sys.stderr)
        return {}
    return {name: Record.from_json(entry) for name, entry in raw.items()}


def save_state(path: Path, state: dict[str, Record]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(
        json.dumps({k: v.to_json() for k, v in sorted(state.items())}, indent=2) + "\n"
    )
    os.replace(tmp, path)


def main(raw_manifests: list, env: Env | None = None) -> int:
    try:
        manifests = [parse_manifest(raw) for raw in raw_manifests]
    except ManifestError as e:
        print(f"invalid software manifest: {e}", file=sys.stderr)
        return 2
    env = env or SystemEnv()
    path = state_path(env)
    state = load_state(path)
    failed = []
    for manifest in sorted(manifests, key=lambda m: m.name):
        if not env.platform.matches(manifest.platforms):
            continue
        if next(candidates(manifest, env), None) is None:
            # Not a failure: a manifest need not cover every platform, and a
            # failing script would block every later chezmoi apply.
            print(f"{manifest.name}: skipped, no source usable here", file=sys.stderr)
            continue
        record = install_program(manifest, env, state.get(manifest.name))
        if record is None:
            failed.append(manifest.name)
            continue
        state[manifest.name] = record
        # Saved per program so an interrupted run keeps what it finished.
        save_state(path, state)
    if failed:
        print(f"failed to install: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0
