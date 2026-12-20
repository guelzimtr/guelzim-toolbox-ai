# Guelzim Toolbox AI

Claude Code plugin marketplace by Tarik GUELZIM.

## Plugins

| Plugin | Description |
|---|---|
| [3brains](plugins/3brains) | Multi-agent dev orchestration: Antigravity plans, Codex and Claude implement (optionally in parallel worktrees), independent review, quality gates, a guard hook and usage-limit failover. |

## Install

```
/plugin marketplace add guelzimtr/guelzim-toolbox-ai
/plugin install 3brains@guelzim-toolbox-ai
```

Update:

```
claude plugin marketplace update guelzim-toolbox-ai
claude plugin update 3brains@guelzim-toolbox-ai
```

Then restart Claude Code. If an update reports "already at latest" when it is not, delete `~/.claude/plugins/cache/guelzim-toolbox-ai` and reinstall.

## Security

Plugins here include agents, skills and hooks that run with your tools and can execute commands on your machine. Read a plugin before installing it and pin to a tagged release if you need stability.

## Development

Each plugin has its own tests and release check. Run them from the plugin directory, for example `cd plugins/3brains && python3 -m unittest discover -s tests && python3 scripts/check_release.py`. Bump the version in every place the release check lists, update the plugin CHANGELOG, tag `vX.Y.Z`.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 Tarik GUELZIM.
