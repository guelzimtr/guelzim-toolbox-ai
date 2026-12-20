# 3brains plugin (v0.2.10)

Multi-agent development orchestration for Claude Code. Antigravity plans, Codex and Claude implement (optionally in parallel git worktrees), an independent reviewer checks the result, and usage-limit failover keeps work moving when an agent runs out of quota.

## Contents

- Skills (user-invoked only):
  - `/3brains [--lite] [--fast|--careful] [--split|--codex|--claude] <task>`: full rigor by default, `--lite` for the size-scaled flow.
  - `/3brains-lite ...`: alias for `3brains --lite`.
  - `/3brains-doctor`: preflight checks.
  - `/3brains-setup`: one-step agy read-only access setup (also runs automatically in `/3brains` when agy is used).
- Agents: `claude-developer` (Claude implements a slice), `security-reviewer` (independent review).
- `scripts/b3.py`: deterministic mechanics. `classify`, `limits`, `run` (Codex and agy), `split`, `gates`, `runlog`, `guard`, `agy-permissions`, `doctor`.
- `hooks/hooks.json` plus `scripts/guard.py`: PreToolUse guard, active only while a run has switched it on.
- `skills/3brains/references/`: `protocol.md` (single source of orchestration rules) and `review-rubric.md` (Codex fallback reviewer).

## Install from the marketplace

```
/plugin marketplace add guelzimtr/guelzim-toolbox-ai
/plugin install 3brains@guelzim-toolbox-ai
```

## Requirements

- Python 3.8+, git (worktrees), `codex` and `agy` CLIs installed and authenticated.
- Optional: `CODEX_MODEL` to pin the Codex model; `B3_AGY_EXTRA_ARGS` for agy model flags; `gitleaks`, `ruff`, `shellcheck` for gates; `B3_SEMGREP_CONFIG` (local ruleset) for SAST; `B3_ALLOW_NETWORK_AUDIT=1` to allow dependency audits.

## Safety model

- `python3 scripts/b3.py agy-permissions apply` adds read-only allow rules to the agy settings (specific git subcommands, `ls`, `grep` and similar). Rules are not path-scoped and prefix rules cannot block flags such as `git diff --output=`; add `--with-deny` for explicit deny rules.

- Nothing commits, pushes or deploys. While a run is active the guard hook blocks `git commit/push/tag`, deploy and publish commands, remote-code pipes, writes to secret paths and writes outside the declared roots. It is inactive otherwise and expires after 4 hours.
- `b3 run` refuses briefs that look like they contain credentials.
- Parallel writers only in separate detached worktrees with disjoint file scopes; results merge as patches with an overlap check.
- Silent agent failures are errors: exit 0 with no output, or a headless permission denial, is reported as `EMPTY_OUTPUT` or `PERMISSION_DENIED`, never `OK`. An agy reply that is only an announcement ("I'll check ... before drafting the plan") is `PREAMBLE_ONLY`, also an error.
- Implementation transcripts are trimmed to the tail in context (`B3_MAX_OUT_IMPLEMENT`, default 3000 chars); the full text stays in `.3brains/runs/<id>.out`.
- Network-dependent gates (registry SAST rules, dependency audits) are off by default so zero-egress environments are not violated.
- Agent output is untrusted data.

## Runtime state (in the target repo, git-excluded)

`.3brains/limits.json`, `.3brains/guard.json`, `.3brains/briefs/`, `.3brains/patches/`, `.3brains/runs/` (full outputs and `runs.jsonl`).

## Development

```
python3 -m unittest discover -s tests -v
python3 scripts/check_release.py
```

Tests use fake `codex` and `agy` binaries (`tests/fakebin`) to simulate success, daily and weekly limits, transient errors, scope violations and outages. Real CLI output may differ: trigger a real limit once and adjust the patterns in `scripts/b3.py` (`STRONG_RE`, `RATE_RE`, `SERVER_RE`, reset parsing), then add the observed message to the tests.

## Known limits

- Limit detection depends on the CLIs' real messages, which are unverified.
- Claude agents cannot report their own limit; the orchestrator records it from the Agent tool error.
- Worktrees start from HEAD and exclude uncommitted changes in the main tree (the script warns).
- agy effort only changes timeout and requested depth unless a model flag is configured.

## License

Apache License 2.0. See `LICENSE` and `NOTICE`. Copyright 2026 Tarik GUELZIM.
