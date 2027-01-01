# Changelog

## [0.8.0] - 2027-01-01

To check when upgrading: a changed `.env` or other ignored credential inside a submodule or nested repository now fails the scope check.

- Guard: Words such as `hash`, `PATH` or `shopt` in the arguments of `echo`, `printf`, `grep`, `rg`, `git commit`, `git log` and `git grep` are no longer taken for commands, as long as the call holds only other simple commands such as `cd`, `cat` and `touch` (#35).
- Guard: Accept `rm`, `touch`, `chmod` and `sed -i` behind `git ls-files | xargs`, after checking every listed file (#9).
- Scope check: Find ignored credentials in submodules and nested repositories, and list other changed ignored files as `IGNORED_CHANGED` (#12).
- Tests cover the two real Codex usage limits seen so far (#33).

## [0.7.1] - 2027-01-01

To check when upgrading: `gates --task` now fails for a class M or L task that Claude did alone without a recorded reason.

- agy: Runs from a linked worktree can read their brief again. They failed with `PERMISSION_DENIED`, and Claude planned instead. The `FIX` line no longer suggests adding rules that are already there (#40).
- Routing: `runlog task` names the planner and implementer and shows which agents are available now, `runlog route` records why Claude took over, and the new `routing` gate checks it. Limits are checked again for every task (#41).
- Codex: Tell it not to start 3brains inside its own run, even if the project's instructions demand it, and point out implementation runs that changed no files (#42).

## [0.7.0] - 2027-01-01

To check when upgrading: finish or clean up a running split first. `split apply` now needs the state that `split create` records. For a split started by an older version, inspect the main checkout and add `--accept-main`.

- Split runs: `split create` records the state of the main checkout, and `split create` and `split apply` refuse with `MAIN_CHANGED` when it changed. `--accept-main` continues after an intended change. The manual scope check is gone from the protocol (#11).
- Scope check: Tags that a `git fetch` brings during a run are listed as `NEW_TAGS` and no longer fail it (#10).

## [0.6.0] - 2027-01-01

To check when upgrading: the lint gate now finds Python and shell files in subfolders, so a project whose lint was skipped before can fail it.

- Review rounds: `b3` refuses work above the limit of a task, three rework rounds or one in lite mode. `runlog extend` allows more after the user agrees (#29).
- Later reviews: New `review-diff` writes what changed since the last review. The protocol starts a new reviewer with the open findings and that diff instead of continuing the old one (#26).
- Cost: `runlog usage --continued` counts a continued agent once, and `runlog cost` separates first and later reviews (#30, #26).
- Lint gate: Find files through Git, skip dependency folders, and say why no linter ran (#31).

## [0.5.0] - 2027-01-01

To check when upgrading: with the guard on, a wildcard in Bash no longer matches hidden files unless it starts with a dot, so `cat *` passes where a `.env` exists.

- Guard: Follow the shell's rule for wildcards and hidden files. Commands that turn on `dotglob` or a similar option are still checked against hidden files (#6).
- Guard: Resolve `$(git rev-parse --show-toplevel)`, for example in `cd "$(git rev-parse --show-toplevel)" && touch a/x` (#7).
- Guard: Evaluate `find` expressions instead of matching their parts. Exclusions in one alternative, after `-mindepth` or `-depth`, or that miss the folder itself no longer count as full ones. Protected folders can hold files of any type, so `find . -type l -exec touch -h` needs the exclusions too (#23).
- Guard: Treat `[^...]` as a negated set, as Bash and `find` do. `rm -rf .[^.]*` is refused in a repository root.
- Secret scan: Accept ordinary words in `page_token`, `next_token`, `next_page_token`, `continuation_token` and `csrf_token` (#8).
- Tests run on Python 3.8, 3.11 and 3.14 on Linux and on Python 3.14 on macOS, with `ruff` as a linter (#13).
- README: Say that edits during an agy run are detected, and that the tests run on macOS (#34).

## [0.4.1] - 2026-12-26

To check when upgrading: with the guard on, `find . -type f -exec sed -i ...` must now leave out `.3brains` as well as `.git`, and `patch`, `mkdir`, `git apply`, `gzip` and `gunzip` cannot write outside the allowed folders.

- Agent runs: Report timeouts with the time limit and retry advice, and record `timed_out` in the run log.
- Guard: Accept blank arguments in reading commands, such as `tr 'x' ' '` and `cut -d ' '`.
- Guard: Block unfiltered `find -exec` writes that can reach protected `.3brains` state and suggest the exclusion.
- Guard: Check write destinations for `patch`, `mkdir`, `git apply`, `gzip` and `gunzip`, including through `xargs`.
- Guard: Follow folder changes and variable assignments in literal `eval` commands when checking later writes.
- Track task size, agent usage including retries, gate results, reviews and user outcomes. `b3 runlog cost` reports measured and estimated costs per agent and accepted change.

## [0.4.0] - 2026-12-26

Behaviour changes to check when upgrading:
- Every agent run is now checked, not only writing ones. An edit during an agy plan or a Codex review exits 13.
- Some changes violate the scope whatever `--files` says: ignored credentials, Git config, hooks and info files, and moved branches, tags or stash (`REFS_MOVED`). In `--files`, `*` no longer crosses `/`; use `**`.
- Transcripts, and patches of removed worktrees, are deleted after 30 days. Set `B3_KEEP_RUNS_DAYS=0` to keep them.
- While the guard is on, reading a secret file is blocked too, and a write to a path the guard cannot resolve is refused.
- `gates` runs every detected test suite, and `make test` only when there is no other.

Guard:
- Reads: checks Read, Grep and Bash paths, globs and git objects for credential names. `.env.example` and source files such as `credentials.py` are not secrets. Folder searches can still expose secrets.
- Writes: covers downloads, uploads, archives, permission changes, more ways of deleting a whole write root, and `.3brains.json`. It resolves simple variables, globs and braces.
- `find`: only a real name filter allows deletion, and `-exec` commands are checked with the paths they would get. Write commands behind `xargs`, and `scp` or `rsync` to a remote host, are refused.
- Commands: looks inside shell options, package launchers (`npx`, `pnpm exec`, `yarn dlx`) and Git aliases. Blocks pulls, risky Git configuration, remote, ref, reflog and pruning commands, and more publishing forms. `gh` uses a read-only allow list.
- An inspection that takes longer than 7 seconds is refused, because a hook that times out does not block. The guard is also found from the project folder and the target file.
- Ordinary globs, `jq`, `sed` and `awk` programs, inline code, commit messages and search patterns are not mistaken for protected paths.

Scope checks:
- New `scope start` and `scope check` for edits by Claude, also used on the main checkout during split runs.
- Detect branch switches, index changes, and edits in dirty submodules (also those git is told to ignore) and nested repositories. Hook files tracked in the repository follow the scope, and ignored key files in dependency folders do not count.
- A failed snapshot says why. An interrupted run reports `SCOPE_CHECK: UNVERIFIED`.
- Writing runs and `scope start` renew an active guard.

Agent runs and secrets:
- Recognised credentials are redacted in transcripts, status fields, limits, gate results, the run log and error messages.
- The secret scan covers staged content and the whole repository, reports locations only, and fails on read errors. It knows more token formats, ignores ordinary words in names such as `cache_key`, and no longer slows down on long runs of characters.
- agy receives the brief as a temporary private file instead of an argument, and session deny rules when the CLI supports them.
- Usage limits: recognises short limit replies with exit 0 and the current Codex wording, and no longer reports `PERMISSION_DENIED` because a transcript quoted that text before the limit message.
- `codex --mode plan` runs in the read-only sandbox, needs a reply and may not change files.
- A long agy plan that mentions an unreadable file is no longer rejected.

Documentation: the README is now a short user guide. Details moved to `docs/` (how it works, reference, safety, troubleshooting). Corrected: `--fast` and `--careful` apply to lite mode only, commands are shown in their full `/3brains:` form, and the notes on limit detection match the code.

## [0.3.0] - 2026-12-23

Behaviour changes to check when upgrading:
- `gates` exits 16 (`INCOMPLETE`) instead of 0 when no tests ran, and rejects unknown `--only` names (exit 12).
- `guard on --allow-commit` no longer allows `git push` or creating and deleting tags.
- `split create` refuses submodules and repositories with a separate git directory. `split clean` refuses worktrees it did not create or that hold uncollected edits.
- An out-of-scope change prints `STATUS: SCOPE_VIOLATION` (exit 13, as before) instead of `STATUS: OK`.

Changes:
- Fixed: `b3 run` missed agent edits to files that were already modified or untracked before the run, and agent reverts of uncommitted edits, so an out-of-scope change could be reported as `OK`. Scope checks, `CHANGED_FILES` and `PARTIAL_STATE` now compare file contents as well as git status, and a rename reports both paths.
- Safer `b3 run` for writing agents: Codex is not started if the working tree state cannot be recorded, and a finished run whose changes cannot be checked is an `ERROR`, never `OK`. An agent commit is reported (`HEAD_MOVED`, exit 13) and its files are checked. Failed runs also list changed files and scope violations.
- `b3 run` no longer retries a transient failure automatically once the agent has changed files, so partial work is not applied twice.
- State safety: a private advisory lock serializes limits, manifest, exclude and run-log updates. Atomic private writes replace regular files, and symlinked state paths, patches, exclude and probe markers are refused. The exclude entry is matched as a whole line and existing exclude modes are preserved. User-selected brief and apply-patch inputs can use symlinked parent directories; final file symlinks are refused.
- Split is manifest-based and idempotent. Validate all slices before creation, reuse clean registered worktrees at HEAD, roll back new worktrees on failure, capture binary patches and both rename paths, and skip already-applied patches. Apply remaining patches together. Clean now refuses untracked, foreign or uncollected worktrees (exit 3), reporting ignored files separately. `--force` permits discarding uncollected edits and ignored files only for verified tracked slices. Cleanup removes missing tracked worktree registrations individually. Creation refuses submodules and separate git directories, and collection refuses new nested Git repositories.
- agy settings: resolve existing settings symlinks, preserve modes, create unique mode-preserving backups, validate the allow/deny lists and JSON, and leave unchanged settings untouched. Dangling links and non-regular targets are refused.
- agy runs include fixed headless instructions derived from the allow list. New `NO_PLAN_BODY` (exit 12) rejects short replies that merely point to a plan file. Structured short plans remain valid. Probes require the expected successful answer, retry once if inconclusive, and cache only PASS.
- Agent subprocesses run in their own session and are killed as a group on every exit path before the scope check continues, including normal exit, timeout, SIGINT, SIGTERM and SIGHUP. Invalid UTF-8 in agent output is replaced. Short progress messages appear on stderr.
- Guard now inspects parsed shell commands, compound shell syntax, common command prefixes, nested shell commands, literal shell input, literal directories and common Bash write targets. Unexpected inspection errors block operations. Malformed, unreadable or symlinked guard state uses strict active defaults. `guard off` safely removes a guard-file symlink; a symlinked state directory must be removed by hand. `--allow-commit` allows the listed history operations only. In the recognised command forms, pushes, tag creation/deletion and listed destructive git operations are blocked regardless of commit permission. The guard is a safety net, not a sandbox.
- Fixed: `b3 run` could hang after a timeout, or report a finished run as a timeout, when a process that had left the agent's process group kept its output open. It now returns the agent's real result as soon as the agent ends, waits at most 5 seconds for remaining output, and prints `DETACHED_PROCESS`. An ignored SIGHUP (`nohup`) stays ignored.
- Fixed: ordinary errors that mention a limit (for example a failing assertion about a "token limit", or limit messages quoted earlier in a transcript) were classified as a usage limit and could trigger a failover. Only provider wording in the last 20 lines of each stream counts, each stream is judged on its own, and a full disk quota is an ordinary error. Added wording found in codex-cli 0.174.0 (including the spend cap) and agy 1.6.2.
- Fixed: reset times such as `3h20m15s` and `1.898s` were misread, and clock times (`try again at 3:15 PM`) were ignored. `RESET_ESTIMATED` says when a message gave no usable time and `b3` chose a default.
- `gates` now reports a `status` (`PASS`, `FAIL`, `INCOMPLETE`) and a `skipped` list. Behaviour change: when the tests gate was requested but no tests ran, it exits 16 (`INCOMPLETE`) instead of 0. This covers pytest, unittest, go, cargo and node output from any test command, and test files that the unittest fallback cannot run. Unknown `--only` names are an error (exit 12). It runs `unittest` suites when pytest is not installed, and a project can set its own command in `.3brains.json` (`{"test_cmd": "..."}`).
- Guard: closed gaps for `((cmd); ...)`, blocks piped to a shell, `time { ...; }`, `coproc`, `$'...'` strings, empty `case` statements, `$$'...'`, `$"..."`, `flock`, `taskset`, `chrt`, `busybox`, `doas`, `uv run` and `poetry run`. Arguments after `timeout`, `nice`, `xargs` and similar are no longer mistaken for commands when the command is a known reader (`timeout 5 grep rm file` is allowed). With an unknown command, option or variable, the guard still searches all arguments.
- Documented run phases, Codex and agy commands, prompt delivery, provider access, failure statuses, safe retries and guard limitations. Added regression coverage for parallel state writes, symlink safety, split retries, guard parsing and child process termination.

## [0.2.10] - 2026-12-20
- New `PREAMBLE_ONLY` status (exit 12): an agy run that exits 0 with only a short announcement and no result is a failure, not `OK`. Seen in real runs, where it was silently accepted.
- `agy` probe (`doctor --probe`, `setup-agy`) hardened: a permission-denial message anywhere in the output is a FAIL even when agy also printed text; the probe asks for a command result, retries once when agy only announces a step, and reports WARN (inconclusive) instead of PASS. `setup-agy` returns `ok` with `verified: false` in that case. The failure detail now quotes the denied command, and the hint recommends `--with-readers` only for `cat`, `head` or `tail`.
- Protocol: `PREAMBLE_ONLY` handling. 4 new tests.

## [0.2.9] - 2026-12-20
- Licensed under Apache-2.0: `LICENSE` (canonical text, verified by hash in `check_release.py`), `NOTICE`, `license` field in `plugin.json` and the marketplace entry, SPDX headers in the Python scripts.

## [0.2.8] - 2026-12-20
- Repository moved to the Guelzim Toolbox AI marketplace layout: the plugin lives in `plugins/3brains/` and `marketplace.json` is at the repository root (`source: ./plugins/3brains`). `check_release.py` finds the marketplace file in either layout. `plugin.json` gains `homepage` and `repository`.

## [0.2.7] - 2026-12-20
- Fixed: README title still showed v0.2.4 in 0.2.5 and 0.2.6. `check_release.py` now fails if the README title version differs from `plugin.json`, so it cannot drift again.

## [0.2.6] - 2026-12-20
- Context control: `b3 run` in implement and remediate modes now returns only the last 3000 characters of the agent transcript (plus the status block and changed-file list) and points to `OUTPUT_FILE` for the rest. Plan and review modes still return up to 60000 characters. Override with `B3_MAX_OUT_IMPLEMENT` and `B3_MAX_OUT`.
- 2 tests (45 total).

## [0.2.5] - 2026-12-20
- agy read-only allow list extended with `cut`, `nl`, `diff`, `du`, `basename`, `dirname`, `realpath`, `readlink` (26 rules). Existing installs pick up the new rules on the next `setup-agy` or `agy-permissions apply`; existing entries are never reordered or removed. Note: `cut`, `nl` and `diff` can print the contents of any file agy can reach.

## [0.2.4] - 2026-12-20
- Marketplace renamed to `guelzim-toolbox-ai` ("Guelzim Toolbox AI"). Marketplace names must be kebab-case, so the display name is carried in `metadata.description`. Install with `3brains@guelzim-toolbox-ai`. Remove any install made from the old `tarik-tools` marketplace first.

## [0.2.3] - 2026-12-20

### Added
- `b3.py setup-agy [--with-readers] [--if-needed]`: applies the base read-only agy rules when missing, then verifies them with one headless probe. `--if-needed` is a no-op while the rules and a passing probe marker are in place. A failed probe returns `PROBE_FAILED` with the next step.
- `/3brains-setup` skill for one-step setup.
- `/3brains` runs `setup-agy --if-needed` in Phase 0 when agy is used, so read-only access is configured automatically (base rules only; `--with-readers` always needs the user's agreement).
- 3 tests (42 total).

## [0.2.2] - 2026-12-20

### Fixed
- `b3 run` no longer reports `STATUS: OK` when an agent exits 0 with no output. A headless permission denial (agy "auto-denied" / "cannot prompt") now returns `STATUS: PERMISSION_DENIED` (exit 15) with the exact fix command; any other silent agy run, or a silent Codex review, returns `STATUS: EMPTY_OUTPUT` (exit 12). Neither is recorded as a usage limit and neither triggers failover.

### Added
- `b3.py doctor --probe`: one cheap headless agy call that verifies agy can actually run commands.
- `b3.py agy-permissions ... --with-readers`: opt-in `cat`, `head`, `tail` rules (they can read any file, secrets included).
- Protocol: never re-run an agent with the same brief and settings after exit 12 or 15; fix the cause once, retry at most once.
- 5 tests (39 total).

## [0.2.1] - 2026-12-20

### Added
- `b3.py agy-permissions check|apply|print [--with-deny]`: merges read-only allow rules (specific git subcommands and safe inspection commands) into `~/.gemini/antigravity-cli/settings.json` (`B3_AGY_SETTINGS` overrides the path). Preserves existing keys, writes a timestamped backup, validates before replacing, and refuses to touch invalid JSON. `--with-deny` also adds deny rules for `git push`, `git commit`, `rm -rf` and `sudo`.
- `/3brains-doctor` reports whether the agy read-only rules are present.
- 4 tests for the above (34 total).

## [0.2.0] - 2026-12-20

### Added
- `scripts/b3.py`: deterministic helpers. Failure classification (limit, transient, error), usage-limit state with reset tracking, `run` wrapper for Codex and agy with timeouts, retry and scope checks, parallel worktree split with patch collect and apply, quality gates (tests, lint, secret scan, optional SAST and audits), run log, guard control, doctor.
- `hooks/hooks.json` and `scripts/guard.py`: PreToolUse guard that blocks commits, pushes, deploys and out-of-scope or secret-path writes while a run is active.
- `3brains-doctor` skill: preflight checks.
- `tests/`: 30 tests with fake `codex` and `agy` CLIs covering limits, failover state, split and guard.
- Release hygiene: CHANGELOG, marketplace manifest, CI, `scripts/check_release.py`.

### Changed
- Single `3brains` skill with full (default) and `--lite` modes; `3brains-lite` is an alias.
- Single-source protocol and review rubric; no more duplicated protocol file.
- Codex and Antigravity are invoked through `b3.py` instead of haiku wrapper agents (`agy-architect` and `codex-developer` removed).
- `security-reviewer` accepts `GATES:`; Codex read-only review is the fallback reviewer.

## [0.1.1] - 2026-12-20
- Author set to Tarik GUELZIM.

## [0.1.0] - 2026-12-20
- Initial release: four agents, `3brains` and `3brains-lite` skills.
