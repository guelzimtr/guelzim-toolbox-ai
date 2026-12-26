# Guelzim Toolbox AI

A Claude Code plugin marketplace by Tarik GUELZIM.

[![check](https://github.com/guelzimtr/guelzim-toolbox-ai/actions/workflows/check.yml/badge.svg)](https://github.com/guelzimtr/guelzim-toolbox-ai/actions/workflows/check.yml)
[![Latest release](https://img.shields.io/github/v/release/guelzimtr/guelzim-toolbox-ai)](https://github.com/guelzimtr/guelzim-toolbox-ai/releases/latest)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

## Plugins

| Plugin | What it does |
|---|---|
| [3brains](plugins/3brains) | Runs a development task with three AI agents: Antigravity (`agy`) plans, Codex or Claude writes the code, and an independent reviewer checks it. Tests and security checks run before you see the result, and nothing is committed or pushed. |

## Quick start

You need Claude Code, Python 3.8+ and git. For the full workflow, also install and sign in to the `codex` and `agy` CLIs. If one of them is missing, Claude can take over its role.

1. Install the plugin in Claude Code, then restart:

   ```
   /plugin marketplace add guelzimtr/guelzim-toolbox-ai
   /plugin install 3brains@guelzim-toolbox-ai
   ```

2. Give `agy` read-only access. This adds a short list of read-only commands to your agy settings and backs up the existing file:

   ```
   /3brains:3brains-setup
   ```

3. Check that everything is ready:

   ```
   /3brains:3brains-doctor
   ```

4. In a git repository, start with a small task:

   ```
   /3brains:3brains-lite add input validation to the signup form
   ```

Setup and the doctor check each make one or two small agy calls, which use a little of your agy quota.

Next: the [3brains guide](plugins/3brains/README.md) covers modes, options, privacy and troubleshooting.

## Update

```
claude plugin marketplace update guelzim-toolbox-ai
claude plugin update 3brains@guelzim-toolbox-ai
```

Restart Claude Code afterwards. Read the [changelog](plugins/3brains/CHANGELOG.md) first: behaviour changes are listed at the top of a release.

To stay on one version, add the marketplace from a release tag instead:

```
claude plugin marketplace add https://github.com/guelzimtr/guelzim-toolbox-ai.git#v0.3.0
```

## Uninstall

```
claude plugin uninstall 3brains@guelzim-toolbox-ai
claude plugin marketplace remove guelzim-toolbox-ai
```

This leaves two things behind: the `.3brains/` folder in each repository where you used the plugin, and the rules added to your agy settings. See [what it leaves on your machine](plugins/3brains/README.md#what-it-leaves-on-your-machine).

## Security

Plugins contain agents, skills and hooks that run commands on your machine with your permissions. Read a plugin before you install it. To report a vulnerability, follow [SECURITY.md](SECURITY.md) and do not open a public issue.

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 Tarik GUELZIM.
