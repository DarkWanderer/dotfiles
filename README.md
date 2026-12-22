# dotfiles

Personal dotfiles, managed with [chezmoi](https://chezmoi.io). See [AGENTS.md](AGENTS.md) for layout and conventions.

## Bootstrap a new machine

```sh
sh -c "$(curl -fsSL get.chezmoi.io)" -- init --apply DarkWanderer
```

Or, from a local clone, run [`install.sh`](install.sh) — it installs chezmoi if needed, then runs `chezmoi init --apply` against the clone.

The first `init` on a machine prompts once for the git email.

## Day-to-day

```sh
chezmoi diff    # preview pending changes to ~
chezmoi apply   # deploy
```
