# Software manifests

Each program chezmoi installs has a manifest at `software/<name>.yaml`. On `chezmoi apply`, `run_onchange_after_install-software.py.tmpl` converts the manifests to JSON with chezmoi's `fromYaml` and passes them to `software/installer.py`. The script reruns when a manifest or the installer changes, and once a day so `latest` manifests and package-manager installs pick up new releases.

## Source priority

The installer tries the sources a manifest lists in this order and uses the first one that works on the machine:

| Order | Key | Used when | Installs to |
| --- | --- | --- | --- |
| 1 | `apt` | `apt-get` exists and the user is root or `sudo` exists | system |
| 2 | `dnf` | `dnf` exists, root or `sudo`; the name resolves as in `dnf install`, so a command name such as `kubectl` works | system |
| 3 | `snap` | `snap` exists, snapd is running (`snap list` succeeds), `snap info` finds the snap, root or `sudo`; installed with `--classic`, which snapd ignores for strictly confined snaps | system |
| 4 | `brew` | `brew` exists and `brew info` finds the formula or cask; a tap-qualified `owner/tap/name` is installed without the lookup, since `brew install` taps it | Homebrew prefix |
| 5 | `winget` | `winget` exists and `winget show --exact --id` finds the package | system |
| 6 | `gh-extension` | `gh` exists and has a token for the active github.com account (`gh auth token --hostname github.com`) | gh's extension directory |
| 7 | `github` | `github.assets` has an entry for this platform | `~/.local/bin`, or `~/.local/share/<name>` for `tree` |
| 8 | `go` | `go` exists and the version is pinned | `~/.local/bin` (`GOBIN`) |

A source that fails (missing package, `sudo` refused, download or build error) falls through to the next. If every usable source fails, the run fails, so chezmoi retries it on the next apply. A manifest with no source usable on the machine (no matching manager, asset or toolchain) is skipped, not failed.

npm packages and vendor `curl | sh` installers are never sources.

## Schema

```yaml
name: tool                    # must equal the file name
platforms: [linux, wsl]       # optional: linux, darwin, windows, wsl; default all
# renovate: datasource=github-releases depName=owner/tool extractVersion=^v(?<version>.*)$
version: "1.2.3"              # quoted; or `latest` (the default) to track the newest release
apt: tool                     # package name or ID, one key per manager
dnf: tool
snap: tool
brew: tool
winget: Owner.Tool
gh-extension: owner/gh-tool   # gh CLI extension, installed with `gh extension install`
github:
  repo: owner/tool
  tag: v{version}             # optional, default v{version}
  assets:                     # <os>-<arch>, os in linux/darwin/windows, arch in amd64/arm64
    linux-amd64: tool_{version}_linux_amd64.tar.gz
  bin: tool                   # command name, or {command: path inside the archive}
  tree: false                 # true: unpack the whole archive, symlink `bin` into ~/.local/bin
go: github.com/owner/tool/cmd/tool
```

- `{version}` in `tag` and asset names expands to the pinned version, or for `latest` to the release tag with the `tag` prefix and suffix removed.
- `{asset}` in a `bin` path expands to the asset name without its archive suffix, for archives that nest everything in a directory of that name.
- Assets ending in `.tar.gz`, `.tgz`, `.tar.xz`, `.tar.bz2`, `.tar.zst`, `.tzst` or `.zip` are unpacked; anything else is the binary itself and needs a single `bin`. `.tar.zst` needs Python 3.14+ or the `zstd` tool.
- `go` builds `<module>@v<version>`, so it requires a pinned version.
- Only list package names checked against the repository: name lookups cannot tell a different program with the same name apart (Debian's `beads` is a gel-image tool).
- `version` applies only to `github` and `go`. Package-manager sources, `gh-extension` included, install and upgrade to the newest release the manager offers (see [State](#state)). Before `gh auth login` the source is unusable, so an extension-only manifest is skipped rather than failed; the next run after login installs it.
- `wsl` matches Linux under WSL, which also matches `linux`.
- On Windows, `.exe` is appended to each `bin` command and archive path that lacks it, so one `bin` serves every platform. GitHub installs go to `%USERPROFILE%\.local\bin`, which is not on `PATH` by default.

## State

The installer records the source, version and created files of each program in `$XDG_STATE_HOME/dotfiles/software.json` (default `~/.local/state`). A program whose record matches the manifest is not downloaded again. When a program moves to a different source, the files the old one created under `~/.local` are deleted, so a stale `~/.local/bin` copy cannot shadow a system package. A program with no record claims the paths its `github` source would create, so copies left by chezmoi externals or installed by hand under those names are deleted too. Package-manager installs are never removed. On every run, an installed `brew`, `winget` or `gh-extension` package is upgraded to the manager's newest release; a failed upgrade is reported but keeps the installed version and does not fail the run, since the next daily run retries it. `apt` and `dnf` packages are not upgraded, because that needs `sudo` and an index refresh, which the system's own update routine does; snapd refreshes `snap` packages on its own.

To rerun outside `chezmoi apply`:

```bash
chezmoi execute-template < "$(chezmoi source-path)/run_onchange_after_install-software.py.tmpl" | python3
```

## Live install test

CI's pytest step on the Ubuntu, macOS and Windows runners runs the rendered script with a fresh state file and fails unless every manifest for that platform installs. On Linux it requires an apt-based host without Homebrew, so brew cannot cover a missing apt, snap or github source. To run it locally, which installs system packages and, on Windows, writes to the real `~/.local`:

```bash
DOTFILES_LIVE_INSTALL=1 uv run pytest -rs tests/test_software_manifests.py::test_every_manifest_installs_on_this_host
```

## Why not chezmoi externals

Externals download one URL per target, so they cannot prefer a system package when one exists, and every platform needs its own template branch.
