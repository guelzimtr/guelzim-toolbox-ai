# Guelzim Toolbox AI

Claude Code plugin marketplace by Tarik GUELZIM.

[![check](https://github.com/guelzimtr/guelzim-toolbox-ai/actions/workflows/check.yml/badge.svg)](https://github.com/guelzimtr/guelzim-toolbox-ai/actions/workflows/check.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

## Plugins

| Plugin | Description |
|---|---|
| [3brains](plugins/3brains) | Multi-agent dev orchestration: Antigravity (`agy`) plans, Codex and Claude implement (optionally in parallel git worktrees), an independent reviewer checks, quality gates run, a guard hook blocks commit/push/deploy, and work fails over to another agent when one hits its usage limit. |

## Quickstart (3brains)

Prerequisites: Claude Code, Python 3.8+, git, and the `codex` and `agy` CLIs installed and authenticated. Without them the plugin degrades: Claude can still implement and review, but there is no Codex or agy delegation.

1. Install:

   ```
   /plugin marketplace add guelzimtr/guelzim-toolbox-ai
   /plugin install 3brains@guelzim-toolbox-ai
   ```

2. Restart Claude Code, then run the preflight:

   ```
   /3brains-doctor
   ```

   It checks the CLIs, git worktrees, the agy permissions, failure-classification patterns and plugin integrity. It makes one small real agy call (a little agy quota). Fix anything it flags before the first run.

3. Give `agy` read-only command access once (headless agy cannot prompt, so unlisted commands are auto-denied):

   ```
   /3brains-setup
   ```

   This adds a short allow-list of read-only commands (specific `git` subcommands, `ls`, `grep` and similar) to `~/.gemini/antigravity-cli/settings.json`, writes a timestamped backup next to it, and verifies with one headless probe. `/3brains` also runs it automatically (no-op when already set) the first time agy is used. Rules and caveats are in the plugin README under the safety model. `--with-readers` (`cat`, `head`, `tail`) is opt-in because it lets agy read any file, secrets included.

4. Run a task on a clean working tree:

   ```
   /3brains <task>                       # full rigor (default)
   /3brains --lite <task>                # size-scaled, lighter flow
   /3brains --split <task>               # Codex and Claude implement in parallel worktrees
   /3brains --fast|--careful <task>      # shift effort down or up
   /3brains --codex|--claude <task>      # force the implementer
   ```

What to expect: a plan, an implementation, quality gates (tests, lint, secret scan), an independent review with a verdict (`APPROVED`, `APPROVED_WITH_COMMENTS` or `CHANGES_REQUIRED`), and a summary. If an agent hits a daily or weekly limit, the other takes over and the limit is recorded in `.3brains/limits.json` (git-excluded) until it resets.

What it will not do: commit, push, tag or deploy. Those stay with you. The guard hook enforces this while a run is active and is inactive otherwise.

Known limit: usage-limit detection relies on the CLIs' real error messages, which have been tested only against fakes. If a real limit is not detected, open an issue with the (redacted) message. See [SECURITY.md](SECURITY.md) before including logs.

Full reference: [plugins/3brains/README.md](plugins/3brains/README.md).

## Update

```
claude plugin marketplace update guelzim-toolbox-ai
claude plugin update 3brains@guelzim-toolbox-ai
```

Then restart Claude Code. If an update reports "already at latest" when it is not, delete `~/.claude/plugins/cache/guelzim-toolbox-ai` and reinstall. Pin to a tagged release if you need stability.

## Security

Plugins here include agents, skills and hooks that run with your tools and can execute commands on your machine. Read a plugin before installing it. To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 Tarik GUELZIM.
