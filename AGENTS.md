# AGENTS.md

This file provides guidance to coding agents when working with code in this repository.

## What This Is

A chezmoi-managed dotfiles repository. Files here are source templates; chezmoi transforms and deploys them to `~`.

## Key Commands

```bash
chezmoi diff          # Preview what chezmoi would change in ~
chezmoi apply         # Apply changes from this repo to ~
chezmoi apply -n      # Dry-run apply (no actual changes)
chezmoi cat <target>  # Show what a file would look like after templating (e.g. chezmoi cat ~/.gitconfig)
uv run pytest tests   # Run the hook and template tests (CI runs them with --locked)
```

## Chezmoi Naming Conventions

- `dot_` prefix → deployed as `.` (e.g. `dot_gitconfig.tmpl` → `~/.gitconfig`)
- `private_dot_` prefix → private file with restricted permissions
- `.tmpl` suffix → processed as Go template before deployment
- `executable_` prefix → deployed with execute permission
- `.chezmoiignore` → patterns excluded from deployment
- `.chezmoi.toml.tmpl` → generates `~/.config/chezmoi/chezmoi.toml` via `chezmoi init` (not `apply`)
- `.chezmoiremove` → targets chezmoi deletes from ~ on apply
- `.chezmoitemplates/` → shared template snippets used via `template`/`include`
- `.chezmoidata.yaml` → values shared by several templates (e.g. `{{ .sccache.cacheSize }}`)

## Templating

Templates use Go template syntax. The primary branching pattern in this repo is OS detection:

```
{{ if eq .chezmoi.os "darwin" }}
  ...macOS config...
{{ else if eq .chezmoi.os "linux" }}
  ...Linux config...
{{ end }}
```

WSL detection uses `{{ .chezmoi.kernel.osrelease }}` containing "microsoft".

## Scripting

Prefer Python over shell for scripts that are consumed or maintained by AI agents (e.g. Claude Code hooks, status line). Shell's quoting and word-splitting rules are an easy source of silent bugs; Python is more robust and easier to modify.

`modify_` files must be `chezmoi:modify-template` templates, not shebang scripts, because Windows can't execute them.

## Architecture

- `dot_bashrc.d/` — modular shell environment setup, numbered for load order
- `software/` — one YAML manifest per installed program plus `installer.py`, run on apply by `run_onchange_after_install-software.py.tmpl`. Add a program by adding a manifest; never npm or `curl | sh` installers. See [docs/reference/software-manifests.md](docs/reference/software-manifests.md)
- `dot_claude/` — Claude Code configuration deployed to `~/.claude/` (settings, hooks, rules, skills, agents)
- `dot_codex/rules/default.rules.tmpl` — Codex CLI permission rules, generated from the `permissions` lists in `dot_claude/settings.json` (edit those, not this file)
- `dot_codex/hooks.json`: Codex hooks, reusing scripts from `dot_claude/hooks/`; a hook registered in both it and `dot_claude/settings.json` must match in command and matcher (tests enforce). `intent-guard.py` is the only blocking `PreToolUse` hook (a file-path check, Bash is not parsed), the rest are advisory `PostToolUse`
- `dot_codex/agents/` — Codex custom agents; `worker.toml` overrides the built-in worker so coding runs on a different model than the orchestrator
- `dot_codex/AGENTS.md.tmpl`, `dot_gemini/GEMINI.md.tmpl` — includes of `dot_claude/CLAUDE.md` (edit that, not these); the Codex one also appends a Codex-only model routing section
- `dot_config/` — XDG config files (htop, systemd user services)
- `private_dot_ssh/` — SSH config and allowed-signers, templated per OS
- `dot_gemini/` — Gemini Code configuration
