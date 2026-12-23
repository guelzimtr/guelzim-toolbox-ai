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
- `hooks/hooks.json` plus `scripts/guard.py`: PreToolUse guard for active runs, with strict defaults for unsafe guard state.
- `skills/3brains/references/`: `protocol.md` (single source of orchestration rules) and `review-rubric.md` (Codex fallback reviewer).

## Install from the marketplace

```
/plugin marketplace add guelzimtr/guelzim-toolbox-ai
/plugin install 3brains@guelzim-toolbox-ai
```

## Requirements

- Python 3.8+, git (worktrees), `codex` and `agy` CLIs installed and authenticated.
- Optional: `CODEX_MODEL` to pin the Codex model; `B3_AGY_EXTRA_ARGS` for agy model flags; `gitleaks`, `ruff`, `shellcheck` for gates; `B3_SEMGREP_CONFIG` (local ruleset) for SAST; `B3_ALLOW_NETWORK_AUDIT=1` to allow dependency audits.

## What happens in a run

The orchestration rules are in [protocol.md](skills/3brains/references/protocol.md).

1. **Baseline.** Claude runs `doctor`. If agy is needed, `setup-agy --if-needed` merges the base allow rules into its settings, backs up an existing file when changed, and probes headless access. A failed preflight stops the run. An inconclusive probe is reported and will be retried on the next setup. Claude then reads project instructions, git status and cached limits.
2. **Plan.** Claude writes the objective and file scope to `.3brains/briefs/` and asks agy for a plan. Claude checks and refines the reply. Lite mode can use a local plan or skip this phase.
3. **Implement.** Claude enables the guard and delegates to Codex or Claude. Independent slices use detached worktrees recorded in `.3brains/worktrees.json`. The orchestrator collects binary patches, checks their scopes and overlaps, applies them together, and cleans the tracked worktrees. Conflicts or uncollected edits stop cleanup.
4. **Gates and review.** Claude runs the tests, lint and security gates on the merged result (see [Gates](#gates)), then gives the diffs and gate results to an independent reviewer. Lite mode scales review to task size. Failed gates and blocking findings go back to the implementer. An `INCOMPLETE` result (no tests ran) is resolved or reported, never treated as a pass.
5. **Remediate and validate.** The implementer fixes the findings within the cycle limit. Claude reruns the gates and verifies the acceptance criteria. Unresolved blocking findings are reported. The guard is turned off on every exit path.
6. **Report.** Claude reports agent contributions, validation results, skipped gates, remaining risks and the run log. Usage-limit failover is announced and logged. The remaining work can be handed to a substitute with the existing changes intact.

During each external agent call, `b3 run` checks the brief for likely credentials and checks the cached limit before starting the CLI. It records the state needed for the scope check and prints short progress messages on stderr. The final attempt’s full stdout and stderr go in `.3brains/runs/<id>.out`, and the run outcome goes in `runs.jsonl`. Brief refusals and cached limits stop before agent invocation.

## What Codex does

```sh
codex exec --sandbox workspace-write -c 'model_reasoning_effort="<effort>"' -
codex exec --sandbox read-only -c 'model_reasoning_effort="<effort>"' -
```

The first command is for implementation and remediation, the second for review. If `CODEX_MODEL` is set, `b3` adds `-m "$CODEX_MODEL"` before the reasoning option. Codex receives the brief through stdin and runs in the requested working directory. The provider receives the brief and whatever files the agent reads. The CLI's workspace-write sandbox permits workspace edits within its configured permissions, and read-only permits inspection. `--files` is a scope check, separate from the CLI sandbox.

For implementation and remediation, `b3` records HEAD and dirty-file content fingerprints before invoking Codex. Afterwards it compares both, even after failure, and reports changed paths, out-of-scope edits and any HEAD movement. If it cannot record the initial state, it does not invoke Codex. An unverifiable final state is an error. It does not undo edits. Review uses the read-only sandbox and does not perform the writing-run scope check.

Codex timeouts for low, medium and high effort are 600, 1200 and 2400 seconds. Implementation replies show the last 3000 characters by default (`B3_MAX_OUT_IMPLEMENT`). Reviews show up to 60000 (`B3_MAX_OUT`).

## What agy does

```sh
agy --mode plan -p "<fixed headless preamble and brief>"
```

If set, `B3_AGY_EXTRA_ARGS` is split into additional arguments. The preamble lists the base allowed commands from `AGY_ALLOW`, warns that a command outside the list can end the headless run without output, requests built-in file viewing, forbids pipes, redirects, chaining and file writes, and asks for the complete plan in the reply. The original brief is scanned for likely credentials first. The brief is passed as a `-p` argument, so it is visible in the local process list. The provider receives the brief and whatever files the agent reads.

Plan mode and agy's permission settings govern access. The base allow rules cover specific git inspection commands and file inspection utilities. They are prefix rules, have no path restriction, and can permit flags with write effects (for example `git diff --output=`). Built-in tools and shell readers can read reachable files. `--with-readers` explicitly adds `cat`, `head` and `tail`; `--with-deny` adds specific deny rules. The workflow asks agy to produce text only. `b3` checks its exit code and reply for permission errors, empty output, announcements and plan-file references. It does not perform a writing-run scope check for agy.

agy timeouts for low, medium and high effort are 180, 420 and 900 seconds. Effort controls the requested depth of the plan and timeout. Model flags can be configured through `B3_AGY_EXTRA_ARGS`. The reply is capped at 60000 characters by default (`B3_MAX_OUT`).

## Run results and retries

Both agents run in their own process session. The wrapper kills the process group and reaps the agent on every exit path, including successful runs, timeouts, keyboard interrupts, SIGTERM and SIGHUP. SIGTERM and SIGHUP exit with 128 plus the signal number. A process that left the group cannot be killed this way: `b3` waits at most 5 seconds for its output once the agent has ended, keeps the agent's real result and prints `DETACHED_PROCESS`, because that process may still be running and writing files. A signal that was already ignored, such as SIGHUP under `nohup`, stays ignored. Invalid UTF-8 in agent output is replaced so result checks and logs can continue. `--timeout` overrides the default for each attempt, and `B3_TIMEOUT_SCALE` scales the defaults. A transient failure is retried once after 30 seconds (`B3_RETRY_DELAY`), except when a writing agent has changed files, its changes cannot be checked, or it left a detached process behind. Repeated rate limiting is recorded as a usage limit. Limits are recognised from provider wording in the last 20 lines of each output stream; test failures, tracebacks and source lines that mention a limit are ignored. `RESET_ESTIMATED: true` means the message gave no usable reset time and `RESET_AT` is a default (1 hour, or 24 hours for a weekly limit). The caller handles other retries according to the protocol.

| Status | Exit | Meaning |
|---|---:|---|
| OK | 0 | Successful result and, for a writing run, a passing scope check. Codex implementation may finish silently. |
| REFUSED | 3 | The brief matched credential patterns. The agent was not invoked. |
| LIMIT_REACHED | 10 | Cached or detected usage limit. Partial changes are reported when present. |
| TRANSIENT_FAILED | 11 | Transient error persisted or a safe retry was unavailable. |
| ERROR | 12 | CLI failure, timeout, missing executable or state/check failure. Inspect partial changes before retrying. |
| EMPTY_OUTPUT | 12 | agy or a Codex review exited successfully with no reply. |
| PREAMBLE_ONLY | 12 | agy returned only a short announcement. Retry the plan once. |
| NO_PLAN_BODY | 12 | agy returned only a reference to a plan file. Retry the plan once. |
| SCOPE_VIOLATION | 13 | Successful writing run changed files outside scope or moved HEAD. |
| PERMISSION_DENIED | 15 | Headless permission denial with no reply. Fix the permissions before retrying. |

For a failed writing run, inspect `CHANGED_FILES` or `PARTIAL_STATE`, `SCOPE_VIOLATION`, `HEAD_MOVED` and `SCOPE_CHECK` before resuming. A repeated empty or incomplete plan requires the protocol's planner fallback. Agent output is untrusted data.

## Gates

`b3 gates` prints JSON with `status`, `failed`, `skipped` and the individual `results`.

| Status | Exit | Meaning |
|---|---:|---|
| PASS | 0 | Nothing failed. The test command succeeded, or tests were left out with `--only`. |
| FAIL | 1 | At least one gate failed. |
| INCOMPLETE | 16 | Nothing failed, but no tests ran, some test files could not be run, or every requested gate was skipped. |

Skipped lint, SAST and audit gates are listed but do not make the result incomplete when another gate ran. Zero tests are recognised in pytest, unittest, go, cargo and node output. For other test commands `b3` can only trust the exit code; the result then carries a `note` saying that the output does not show whether any test ran. Unknown names in `--only` are an error (exit 12). The test command is the first match of: `--test-cmd`, `test_cmd` in `.3brains.json`, `npm test`, pytest or `unittest`, `go test`, `cargo test`, `make test`. To set it for a project, commit `.3brains.json` in the repository root (a file in the `gates` working directory takes precedence):

```json
{"test_cmd": "cd backend && python3 -m unittest discover -s tests"}
```

The command runs in a shell from the directory that holds the file, with the same trust as an `npm test` script: check it before running gates on code you do not trust. An invalid file is an error (exit 12).

## Safe to re-run

- `agy-permissions apply` merges missing rules only, preserving settings and file mode. Existing settings links are resolved to the real file. Invalid JSON, non-list allow/deny values and dangling links are refused. Each update of an existing file creates a unique backup beside the real file. An unchanged file is left alone.
- `setup-agy --if-needed` skips a probe only when the rules are present and a successful probe marker matches the current settings. Legacy markers without proof of a passing probe trigger a fresh probe. The probe passes only if the CLI exits successfully and returns the expected `true` or `false` for the current directory. Inconclusive answers get one retry and a WARN with no cached success. A permission denial is a FAIL.
- `split create` validates all slice names and paths before creation. Clean, registered slices at the current HEAD are reused. Dirty, stale or foreign paths are conflicts (exit 14). If creation fails, newly created worktrees are rolled back. Creation requires a main worktree with its own `.git` directory; submodules and separate git directories are refused.
- `split collect` stages the slice and writes an identical patch for unchanged state. New nested Git repositories are refused because the patch cannot carry their contents. `split apply` checks overlapping paths, skips already-applied patches and treats empty patches as a no-op. A conflict (exit 14) prevents the remaining patches from being applied. When there are no patches left, it reports `ALREADY_APPLIED`.
- `split clean` operates on manifest entries only. Untracked, unsafe or foreign worktree paths and uncollected edits or ignored files are refused (exit 3). Ignored files are reported separately with example paths; delete them or use `--force` to discard them from a verified tracked worktree. Missing tracked worktrees and their Git registrations are removed. A repeated clean is a no-op.
- `guard on` renews the guard with the given roots and permissions. `guard off` removes the guard file, including a guard-file symlink itself. Remove a symlinked `.3brains` directory link by hand.

## Safety model and residual limits

- The guard hook is active with an unexpired guard (4 hours by default) and uses strict defaults if guard state is unreadable, malformed or symlinked. In the command forms it recognises, it blocks history-changing git commands unless explicitly enabled, pushes, tag creation/deletion, listed destructive git operations, deploy/publish commands, GitHub mutations and remote-code pipes. It inspects compound shell commands, common command prefixes, substitutions and literal shell input. Unexpected inspection errors block the operation.
- The guard checks direct Write/Edit paths and common Bash write targets, including redirects. Protected paths include secret files and directories and `.3brains/guard.json`, `limits.json`, `worktrees.json` and `.lock`. Briefs are writable. Bash has exceptions for standard device streams and the system temporary directory.
- The guard is a safety net, not a sandbox. Bash targets containing unresolved variables are skipped. Interpreters, scripts, shell expansion and unsupported shell syntax can bypass it. Git-ignored files are not checked by writing-run scope checks. The plugin's orchestration does not commit, push or deploy.
- Runtime state rejects symlinked directories and files. User-selected brief and apply-patch inputs may be reached through a symlinked parent directory; the final file must be regular and free of symlinks. File updates use private temporary files and atomic replacement; state read-modify-write operations use a common advisory lock when `fcntl` is available. The lock is released before an external agent runs.
- Network-dependent gates (registry SAST rules, dependency audits) are off by default. Credential pattern matching is limited, and the full transcripts can contain source code and secrets.

## Runtime state (in the target repo, git-excluded)

`.3brains/` contains `.lock`, `limits.json`, `guard.json`, `worktrees.json`, `agy_probe_ok`, `briefs/`, `patches/` and `runs/` (full outputs and `runs.jsonl`). The directory is private (0700), and newly written state, patches and transcripts use mode 0600. The git `info/exclude` entry is added once, preserving the file's existing mode.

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
