# dotfiles

Personal macOS (Apple Silicon) configuration, symlinked into place with
[dotbot](https://github.com/anishathalye/dotbot).

> [!WARNING]
> Personal dotfiles — fork and strip out what you do not want before running
> anything:
>
> - **`./install`** — force-links `~/.bin`, `~/.gitconfig`, `~/.config/nvim`,
>   `~/.config/kitty`, and `~/.config/vscode` (replacing existing files), copies
>   `dropbox/rules.dropboxignore` into `~/Dropbox` if present, and merges
>   `agy/settings.json` into `~/.gemini/antigravity-cli/settings.json`.
> - **`git/.gitconfig`** — carries my name, email, GitHub user, and signing key
>   path, with `commit.gpgsign` and `tag.gpgsign` enabled.
> - **`macos/defaults.sh`** — rewrites macOS system preferences and restarts
>   Finder and Dock.
> - **`macos/pinned-casks.sh`** — installs four apps at deliberately older
>   versions.

## Bootstrap on a new machine

```sh
# 1. Xcode command line tools (provides git)
xcode-select --install

# 2. Homebrew
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 3. Clone — path matters, $DOTFILES is hardcoded to ~/.dotfiles
# (`dotfiles-private` is a private submodule; without access, `./install` skips it)
git clone --recurse-submodules https://github.com/xuncheng/dotfiles.git ~/.dotfiles
cd ~/.dotfiles

# 4. Create all symlinks (idempotent; re-run whenever links change)
./install

# 5. Restart as a login shell so .zprofile puts brew on PATH
exec zsh -l
```

One-time steps per machine:

- [Install the packages](#brewfile)
- [Pin the version-locked casks](#version-pinned-casks)
- [Apply the macOS defaults](#macos-system-defaults)
- [Set up commit signing](#commit-signing)

## Layout

| Path                | Contents                                                          |
| ------------------- | ----------------------------------------------------------------- |
| `install.conf.yaml` | dotbot manifest: source of truth for every symlink                |
| `install`           | dotbot entry point (syncs submodule, runs public + private yaml)  |
| `dotbot/`           | git submodule                                                     |
| `dotfiles-private/` | private git submodule: work-only config, kept out of this repo    |
| `config/zsh/`       | zsh config, linked to `~/.config/zsh` (`$ZDOTDIR`)                |
| `config/nvim/`      | Neovim config (native `vim.pack`)                                 |
| `config/tmux/`      | tmux config                                                       |
| `config/kitty/`     | kitty terminal config + themes                                    |
| `config/bat/`       | bat config (`$BAT_CONFIG_PATH`)                                   |
| `config/rg/`        | ripgrep config (`$RIPGREP_CONFIG_PATH`)                           |
| `config/vscode/`    | VS Code custom CSS                                                |
| `git/`              | gitconfig, global gitignore, commit template, log helpers         |
| `agents/`           | shared global `AGENTS.md` and `guard-git-push.py` hook            |
| `agy/`              | Antigravity CLI `settings.json`, merge script, hooks, UI scripts  |
| `claude/`           | Claude Code `settings.json`, `statusline.sh`, `rules/`            |
| `codex/`            | Codex `config.toml` and `rules/`                                  |
| `bin/`              | personal scripts, linked to `~/.bin` (on `$PATH`)                 |
| `npm/`              | `npmrc` (linked to `~/.npmrc`)                                    |
| `dropbox/`          | `rules.dropboxignore`, **copied** into `~/Dropbox` by `./install` |
| `macos/`            | `Brewfile` (linked to `~/.Brewfile`) and macOS setup scripts      |
| `vim/`              | legacy Vim config (`~/.vim/vimrc`, Vim 8+)                        |

## zsh

Startup is split across three files:

- **`.zshenv`** — all shells: env vars, `$PATH`, and `ZDOTDIR=~/.config/zsh` (`~/.zshrc` in `$HOME` is unused).
- **`.zprofile`** — login shells: runs `brew shellenv`, keeps Volta ahead of Homebrew, and caches `$BREW_PREFIX`.
- **`.zshrc`** — interactive shells: sources `scripts/*.zsh`, then `~/.config/zsh-local/*.zsh`, initializes `rbenv`, and loads `zsh-syntax-highlighting` last.

Add shared shell config under `config/zsh/scripts/` (auto-sourced). Put machine-local or private files in `~/.config/zsh-local/` — it sits outside the symlinked `$ZDOTDIR` and loads after `compinit`.

## Neovim

Native `vim.pack` setup: `init.lua` sets leader/builtins, `plugin/*.lua` auto-loads per-feature configs (skipping non-VSCode plugins under `vscode-neovim`), `lsp/` holds LSP configs, and plugin versions are locked in `nvim-pack-lock.json`.

## tmux

Prefix is `C-s`. `C-h/j/k/l` navigate panes and cross into Neovim splits via `nvim-tmux-navigation`. `prefix + r` reloads the config.

## Git

`git/.gitconfig` is linked to `~/.gitconfig` with pretty-log aliases (`git l`, `git r`, `git hp`, etc.) in `git/.githelpers` and a GitHub `users.noreply.github.com` email.

### Commit signing

`commit.gpgsign` and `tag.gpgsign` are always on, using a per-machine SSH signing key at `~/.ssh/id_ed25519_signing` (separate from auth keys):

```sh
# 1. Generate a passphrase (copy from stdout; avoid clobbering the clipboard)
openssl rand -base64 24

# 2. Generate the signing key
ssh-keygen -t ed25519 -C "git signing $(hostname -s)" \
  -f ~/.ssh/id_ed25519_signing

# 3. Store the passphrase in the macOS keychain and load into ssh-agent
ssh-add --apple-use-keychain ~/.ssh/id_ed25519_signing

# 4. Copy the public key and add it as a Signing Key at github.com/settings/keys
pbcopy < ~/.ssh/id_ed25519_signing.pub
```

`config/zsh/scripts/ssh-agent.zsh` reloads keychain keys into `ssh-agent` on boot. To verify locally without `allowedSignersFile`, check for a `gpgsig` header via `git cat-file commit HEAD`.

## AI Agents

Only individual config, rule, and hook files are managed — credentials, sessions, and runtime state stay local. `agents/AGENTS.md` is shared by Codex and Antigravity CLI; `agents/hooks/guard-git-push.py` is shared by Claude Code and Antigravity CLI. When `dotfiles-private` is present, `./install` also links work-only rules and workspace instructions; without it, public configs work standalone.

### Claude Code

- Links `~/.claude/{settings.json,statusline.sh,rules/common,hooks/guard-git-push.py}` (plus `rules/private` from `dotfiles-private`).
- User scope has lowest precedence; keep secrets and per-project/machine overrides in a project's gitignored `.claude/settings.local.json`, never in `claude/settings.json`.

### Codex

- Links `~/.codex/{AGENTS.md,config.toml,rules/common.rules}` (plus `rules/cloudbase.rules` and work `AGENTS.md` from `dotfiles-private`). Existing regular files are not force-overwritten.
- Because `config.toml` is symlinked, Codex may write project trust or local state back into the worktree — inspect `git diff -- codex/config.toml` before committing.
- Validate changes with `codex --strict-config app-server --print-startup-config` and `codex execpolicy check --rules codex/rules/common.rules <cmd>`.

### Antigravity CLI

- Links `~/.gemini/config/{AGENTS.md,hooks.json,hooks/block-sensitive-files.py,hooks/guard-git-push.py}` and `~/.gemini/antigravity-cli/{statusline.sh,title.sh}`.
- `agy/settings.json` is **merged** (not symlinked) into `~/.gemini/antigravity-cli/settings.json` by `agy/merge-settings.py` during `./install`, because `agy` atomically rewrites the file and stores local state (`trustedWorkspaces`, `model`) there; merging updates managed top-level keys while preserving local keys and `0600` mode.
- `agy/hooks.json` registers `PreToolUse` hooks to block sensitive file access (`block-sensitive-files.py`) and guard protected/destructive `git push` (`guard-git-push.py`).

## Brewfile

```sh
brew bundle --global        # install from ~/.Brewfile
brew bundle dump --file=-   # inspect current state without modifying Brewfile
```

`macos/Brewfile` is hand-grouped and omits the four pinned casks below. Avoid `brew bundle dump --force` (flattens grouping and re-adds unpinned casks) and `brew bundle cleanup` (uninstalls the pinned casks).

## Version-pinned casks

```sh
./macos/pinned-casks.sh
```

Installs CleanShot X, Keyboard Maestro, RunJS, and WeChat DevTools from pinned `homebrew-cask` commits. Disable each app's in-app auto-updater after install, and avoid `brew upgrade --greedy`.

## macOS system defaults

```sh
./macos/defaults.sh
```

Contains only deviations from macOS defaults. Intentionally excluded from `install.conf.yaml` because it asks for `sudo`, mutates system state, and restarts Finder and Dock (some changes take effect on next login).

## License

MIT, see `LICENSE`. `dotbot/` and files under `vim/colors/` and `vim/autoload/` carry their own upstream licenses.
