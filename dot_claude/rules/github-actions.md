---
paths:
  - ".github/workflows/*.yml"
  - ".github/workflows/*.yaml"
  - ".github/actions/**/*.yml"
  - ".github/actions/**/*.yaml"
  - "action.yml"
  - "action.yaml"
---

## GitHub Actions security/general practices

* Pin actions to full commit SHAs, not tags/branches (e.g., `@abc123 # v4.2.2`). Use `pinact` if available
* Set top-level `permissions: {}`, grant minimum required per job
* Mask dynamically generated secrets with `::add-mask::`
* NEVER use `pull_request_target`
* NEVER use `${{ github.event.*.body }}` or other user-controlled inputs in `run:` — pass through `env:`
* Set `timeout-minutes` on every job
* Set `persist-credentials: false` on `actions/checkout` unless a step needs to push
* Scope secrets to individual steps, not jobs
* Use OIDC (`id-token: write`) for cloud auth instead of long-lived secrets
* Do NOT use NPM_TOKEN, CARGO_TOKEN, PYPI_TOKEN etc. - use trusted publishing via OIDC
* Prefer actions from the `actions/` org. Ask user before introducing unknown publishers
* Make publishing idempotent: query the registry for the version first, set `skip-existing`, and gate releases behind a `dry_run` `workflow_dispatch` input
* `concurrency`: cancel superseded PR runs, but never cancel `main` or release runs (`cancel-in-progress: false` for releases)
* Build release artifacts across an OS/arch matrix with `fail-fast: false`
* Use `if-no-files-found: error` on uploads
* Prefer 1-2 word names of jobs/workflows: workflow "CI" / job "Build", not "Continuious Integration Workflow / Build And Test Application In GitHub"
* Aggregate pre-checks (lint, formatting, license checks) into separate `check` job that runs prior to main build/test job

## Docker images

* Build and push with `docker/setup-buildx-action` + `docker/build-push-action`, never `run: docker build`; the actions give layer caching and a digest output
* Enable the GitHub Actions cache: `cache-from: type=gha` and `cache-to: type=gha,mode=max`; one `scope:` per image/target when a workflow builds several
* Log in with `docker/login-action` (OIDC-derived token for cloud registries); deploy by the `digest` output of the build step, not by tag
* Tag with `docker/metadata-action` (SHA plus a moving tag) instead of hand-written `--tag` lists

## Rust CI

* Set up the toolchain with `dtolnay/rust-toolchain`, declaring required `components` (`clippy`, `rustfmt`, plus `llvm-tools-preview` for coverage)
* Cache with `Swatinem/rust-cache`, not hand-rolled `actions/cache`; set `add-job-id-key: false` and `cache-targets: false` to share the cache across jobs
* Use `mozilla-actions/sccache-action` with `RUSTC_WRAPPER: sccache` and `SCCACHE_GHA_ENABLED: true` at workflow `env` for compilation caching on top of `Swatinem/rust-cache`
* Install extra tools (`protoc`, `cargo-llvm-cov`, `cargo-nextest`) via `taiki-e/install-action` for fast prebuilt binaries
* Keep a dedicated `cargo fmt --all -- --check` job even when other jobs already install rustfmt
* Lint with `cargo clippy --workspace --all-features --all-targets -- -D warnings`
* Measure coverage with `cargo llvm-cov --workspace --all-features` and upload via `codecov/codecov-action`
* Use `paths-ignore` to skip CI on doc-only changes (`**/*.md`, `docs/**`)
* Publish to crates.io with `rust-lang/crates-io-auth-action` (OIDC), no static `CARGO_REGISTRY_TOKEN`
* Set `CARGO_TERM_COLOR: never` and `RUST_LOG_STYLE: never` in workflow `env`. Add `RUST_BACKTRACE: 1` for test jobs.
* Only use `MSRV`-style checks where it is actually warranted (e.g. in libraries)
