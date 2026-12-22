---
paths:
  - "**/*.rs"
  - "**/Cargo.toml"
---

# Rust development rules

* Always use workspace-level dependencies (use `cargo autoinherit --prefer-simple-dotted` if available)
* Always use `--all-targets` parameter when running `cargo check` or `cargo clippy`
* Never use `unwrap`/`expect`
* Prefer `anyhow` library for errors instead of custom types
* Prefer short form of error handling - `.context(...)?` and `?`
* Do not use `print!`/`println!` - use tracing crate with appropriate level
* Before adding a transitive dependency as direct, check if it is already re-exported
* Prefer [workspace.lints.clippy] settings `expect_used = "deny"` and `unwrap_used = "deny"`
