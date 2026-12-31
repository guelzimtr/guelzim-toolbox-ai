# Contributing

Thanks for helping. This is a best-effort, single-maintainer project: issues and PRs are triaged weekly at best.

## Before you start

- Bug or limit-detection miss: open an issue. Include plugin version, OS, `codex` and `agy` versions, the command, and the redacted error text. Never paste credentials or unredacted `.3brains/runs/` output.
- Security issue: do not open an issue; follow [SECURITY.md](SECURITY.md).
- Larger change or new plugin: open an issue first so we agree on scope.

## Development setup

The code is in `plugins/3brains`:

| Path | Content |
|---|---|
| `scripts/b3.py` | Runs the agents, limits, worktrees and gates |
| `scripts/guard.py` | The hook that checks tool calls |
| `skills/`, `agents/` | Instructions for Claude and its agents |
| `docs/` | User documentation |
| `tests/` | Tests and fake CLIs |

Requirements: Python 3.8+ and git. The plugin scripts use only the standard library. Do not add dependencies without discussion.

```
cd plugins/3brains
python3 -m unittest discover -s tests -v
python3 scripts/check_release.py
```

Run lint from the repository root. Ruff is a development tool only. The plugin has no dependencies.

```sh
uvx ruff@0.17.8 check plugins/3brains
```

All three checks must pass. On every push and PR, CI runs the tests and release check on Ubuntu with Python 3.8 (on Ubuntu 24.04), 3.11 and 3.14 and on macOS with Python 3.14. Lint runs on Ubuntu with Python 3.14.

Tests use fake `codex` and `agy` binaries in `tests/fakebin` (modes such as `ok`, `limit_daily`, `limit_weekly`, `transient_then_ok`, `server_down`, `error`, `scope_violation`, `perm_denied`, `empty`). The two files must stay identical. They do not call real services, so say in your PR if you also tested with the real CLIs.

## Rules for changes

- **Limit and error classification:** if you change patterns in `scripts/b3.py` (`STRONG_RE`, `RATE_RE`, `SERVER_RE`), add the real observed message to the tests, plus a regression test for any false positive.
- **Safety first:** do not weaken the guard, the secret-in-brief refusal, scope checks or the read-only allow-list. Anything that widens what agents may run needs a documented rationale and a test. Commands that can read arbitrary files stay opt-in.
- **No silent success:** a failed or empty agent run must never be reported as `OK`.
- **No egress by default:** network-dependent checks must be opt-in.
- **Single source of truth:** orchestration rules live in `skills/3brains/references/protocol.md`; skills and agents reference it rather than copying it.
- **Docs:** update the CHANGELOG and the page that covers the behavior: the plugin README for users, or `docs/how-it-works.md`, `docs/reference.md`, `docs/safety.md` or `docs/troubleshooting.md`.

## Releasing (maintainer)

Bump the version everywhere `check_release.py` enforces: `plugin.json`, `b3.VERSION`, the plugin entry in the root `.claude-plugin/marketplace.json`, the top CHANGELOG entry and the README title. Run the tests and the release check, merge, then tag `vX.Y.Z`.

## Pull requests

- One logical change per PR, with tests.
- Describe what changed, why, and how you verified it. Say if you tested against the real CLIs and which versions.
- Keep commits free of secrets, local paths and personal data.

## Licensing

By contributing you agree that your contribution is licensed under the Apache License 2.0, as in [LICENSE](LICENSE), with no additional terms.

## Conduct

Be respectful and keep discussion technical. Maintainers may close or lock threads that are not.
