# 3brains plugin (v0.7.0)

Give Claude Code a development task and let three AI agents share the work: Antigravity (`agy`) plans it, Codex or Claude writes the code, and an independent reviewer checks the result. You get the changes in your working tree, with test results and a review verdict. Nothing is committed or pushed unless you ask.

```mermaid
flowchart LR
    T([Your task]) --> P[Plan<br/>agy]
    P --> I[Implement<br/>Codex or Claude]
    I --> G[Gates<br/>tests, lint, secrets]
    G --> R[Review<br/>separate Claude agent]
    R -->|blocking findings| I
    R -->|approved| D([Report and<br/>uncommitted changes])
```

- [Quick start](#quick-start)
- [Choose a mode](#choose-a-mode)
- [Who does what](#who-does-what)
- [What it will not do](#what-it-will-not-do)
- [Privacy and cost](#privacy-and-cost)
- [Configuration](#configuration)
- [What it leaves on your machine](#what-it-leaves-on-your-machine)
- [Known limits](#known-limits)
- [More documentation](#more-documentation)

## Quick start

You need Python 3.8+, git, and the `codex` and `agy` CLIs, installed and signed in.

```
/plugin marketplace add guelzimtr/guelzim-toolbox-ai
/plugin install 3brains@guelzim-toolbox-ai
```

Restart Claude Code, then run these once:

```
/3brains:3brains-setup      # give agy read-only commands
/3brains:3brains-doctor     # check that everything is ready
```

Then, inside a git repository:

```
/3brains:3brains-lite fix the date parsing bug in the CSV import
```

Claude tells you in one line what happens at each step and who is doing it. At the end it reports what changed, who wrote it, which checks ran or were skipped, the open risks and how to undo the change.

A clean working tree is not required, but it makes the result easier to review and undo. Your existing uncommitted changes are left alone.

## Choose a mode

| Command | Use it for | Planning | Review | Fix rounds |
|---|---|---|---|---|
| `/3brains:3brains-lite <task>` | Everyday work | Scaled to task size | Scaled to task size | 1 |
| `/3brains:3brains <task>` | Large or risky changes | Always agy | Always independent | Up to 3 |

Lite mode sizes the task first and tells you which size it chose:

| Size | Typical task | Plan | Default implementer | Review |
|---|---|---|---|---|
| **S** | One file, no new interface | None | Claude | Claude checks its own diff |
| **M** | Several files or a new interface | Short, by Claude | Codex | Independent only if a risk appears |
| **L** | Security, dependencies, migrations or several components | agy | Codex, or a split | Always independent |

Options:

| Option | Effect |
|---|---|
| `--fast` / `--careful` | Lite mode only: force size S or L. |
| `--codex` / `--claude` | Choose who writes the code. |
| `--split` | Codex and Claude work in parallel on separate parts, each in its own git worktree. |
| `--lite` | With `/3brains:3brains`, the same as `/3brains:3brains-lite`. |

## Who does what

| Agent | Role | Can change your files? |
|---|---|---|
| **Claude** (your session) | Directs the run, writes the briefs, runs the gates, checks the result and reports | Yes, for small tasks and when it implements |
| **agy** | Writes the plan | It is told not to and runs in plan mode. Any edit during its run is detected and reported |
| **Codex** | Writes code; can stand in as reviewer in a read-only sandbox | Yes, in the workspace. Out-of-scope edits are detected and reported |
| **`claude-developer`** | Writes code, usually its own part of a split | Yes |
| **`security-reviewer`** | Reviews the merged result | No, its tools are read-only |

If an agent reaches its usage limit, another one takes over and Claude tells you. For any other failure, Claude asks before using a substitute. [How it works](docs/how-it-works.md) explains each step.

## What it will not do

- **Commit, push, tag or deploy** without your explicit permission. While code is being written, a guard hook blocks these commands in the forms it recognises.
- **Undo your work.** It never reverts or overwrites your uncommitted changes.
- **Send a brief that looks like it contains credentials.** `b3` refuses to start the agent.
- **Hide missing checks.** If no tests ran, the result is `INCOMPLETE`, not a pass.

The guard is a safety net, not a sandbox: scripts and unusual shell syntax can get past it. Read [Safety](docs/safety.md) before using the plugin on sensitive code.

## Privacy and cost

- **What leaves your machine:** Codex and agy send the brief, and any files they choose to read, to their providers. Do not use the plugin on code you may not share with them.
- **What it uses:** each run draws on your Codex, agy and Claude quotas. Lite mode uses the least.
- **Local transcripts:** full agent output is kept in `.3brains/runs/` and can contain source code or secrets. Redact it before sharing.

## Configuration

None of this is required.

**Tell the plugin how to run your tests.** It detects npm, pytest, unittest, Go, Cargo and `make test`. For anything else, commit a `.3brains.json` file in the repository root:

```json
{"test_cmd": "cd backend && python3 -m unittest discover -s tests"}
```

**Pick models and effort** with environment variables:

```sh
export CODEX_MODEL="<model name>"               # model for Codex
export B3_AGY_EXTRA_ARGS="--effort high"        # extra flags for agy
```

**Enable more checks** by installing `ruff`, `shellcheck`, `golangci-lint` or `gitleaks`. SAST and dependency audits are off until you turn them on. All settings are in the [reference](docs/reference.md#environment-variables).

## What it leaves on your machine

| Where | What | How to remove it |
|---|---|---|
| `.3brains/` in each repository | Briefs, patches, transcripts, limits and guard state. Excluded from git and readable only by you | Delete the folder when no run is active. If you used a split, run [`split clean`](docs/reference.md#split) first |
| `<repository>-wt-<part>` beside the repository | Split worktrees, normally removed during the run | `split clean` |
| `.git/info/exclude` | One line that ignores `.3brains/` | Delete the line |
| `~/.gemini/antigravity-cli/settings.json` | Read-only command rules for agy, with a backup next to the file | Delete the rules or restore the backup |

## Known limits

- The guard and the scope check do not catch everything. See [Safety](docs/safety.md#what-the-guard-cannot-catch).
- Usage-limit wording was taken from the CLIs, but a real limit has not been triggered in testing. If one is missed, [open an issue](../../CONTRIBUTING.md) with the redacted message.
- Split worktrees start from your last commit, so they do not include uncommitted changes. Claude warns you about this.
- The effort level sets agy's timeout only. To change how hard it thinks, use `B3_AGY_EXTRA_ARGS`.
- Tested on Linux and macOS. The macOS tests use fake CLIs, not the real Codex and agy. Windows is not supported.

## More documentation

| Page | What it covers |
|---|---|
| [How it works](docs/how-it-works.md) | Each step of a run, and exactly how Codex and agy are called |
| [Reference](docs/reference.md) | `b3.py` commands, result statuses, exit codes, gates and settings |
| [Safety](docs/safety.md) | The guard, scope checks, what is safe to repeat, and what can get through |
| [Troubleshooting](docs/troubleshooting.md) | Common problems and fixes |
| [Changelog](CHANGELOG.md) | Changes in each version |
| [Protocol](skills/3brains/references/protocol.md) | The rules Claude follows during a run |

To work on the plugin itself, see [CONTRIBUTING.md](../../CONTRIBUTING.md). To report a vulnerability, see [SECURITY.md](../../SECURITY.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Copyright 2026 Tarik GUELZIM.
