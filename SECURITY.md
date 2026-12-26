# Security Policy

## Supported versions

Only the latest tagged release of each plugin receives security fixes.

## Reporting a vulnerability

Do not open a public issue for a vulnerability.

Use GitHub private vulnerability reporting: **Security** tab of this repository, then **Report a vulnerability**. Include the plugin and version (`b3 version`), affected files, a reproduction, and the impact you see.

You can expect an acknowledgement within 7 days and a status update within 30 days. This is a best-effort, single-maintainer project: there is no bug bounty and no guaranteed fix timeline. Coordinated disclosure is appreciated; please allow a fix to ship before publishing details.

## Scope

In scope:
- The guard hook (`scripts/guard.py`) being bypassed: a prohibited git history operation, push, tag creation/deletion, deploy, explicit secret read, protected-path write or write outside the declared roots getting through a covered tool operation while the guard is active.
- `b3 run` leaking credentials, accepting a brief it should refuse, or running with broader permissions than documented.
- `agy-permissions` writing rules broader than documented, or corrupting the agy settings file.
- Path traversal, command injection or unsafe handling of untrusted agent output in `scripts/`.
- Patch collection or apply (`split`) writing outside the intended worktree or repo.

Out of scope:
- Behavior of the third-party `codex`, `agy` or Claude Code tools themselves. Report those upstream.
- Prompt injection that requires the user to knowingly grant extra permissions.
- The documented limits of the guard and agent permissions. The guard is a safety net, not a sandbox. Folder-wide searches and unresolved read paths can expose credentials, interpreters and scripts can bypass the hook, and ignored files other than selected credential names escape scope checks. The guard is inactive without guard state or after expiry. agy prefix allow rules cannot block every flag (for example `git diff --output=`), and `--with-readers` allows `cat`, `head` and `tail`, which can read any reachable file including secrets.

## Design notes for reviewers

- The orchestration does not commit, push or deploy. The guard is active with an unexpired guard file (4 hours by default), or with unsafe guard state. Invalid, unreadable or symlinked guard state activates strict defaults with only the main write root and no commits. `guard off` unlinks a symlinked guard file itself. State commands refuse a symlinked state directory; remove the link by hand.
- `--allow-commit` enables commit, cherry-pick, am, merge, pull, rebase and revert. Pushes, tag creation/deletion and listed destructive git commands are blocked in the command forms the guard recognises. It inspects common compound syntax, command prefixes, substitutions and literal shell input, and blocks unexpected inspection errors. The guard checks direct writes and common Bash write targets, including redirects, against the roots and protected paths. Bash also permits standard device streams and the system temporary directory. Unresolved Bash write targets are refused. The hook protects `.3brains.json` and state controls, checks explicit Read, Grep and Bash paths for known credential names and resolves symlinks. It inspects common package launchers and Git aliases and blocks recognised config, remote, local-branch fetch and reflog mutations and immediate pruning. Bash write checks cover a list of known commands. An inspection that takes longer than 7 seconds is refused.
- Runtime state uses a private directory, private atomic files and an advisory lock (when `fcntl` is available). Symlinked state files, collected patch paths and exclude paths are refused. User-selected brief and patch inputs resolve parent directories and refuse symlinked final files. The mode of an existing exclude file is preserved. agy settings symlinks are resolved deliberately, with mode-preserving unique backups and JSON validation.
- Split creation tracks worktrees in a manifest and refuses submodules and separate git directories. Collection records digests and refuses newly added nested Git repositories. Apply checks overlaps and applies remaining patches together, skipping empty/already-applied patches. Cleanup verifies registered worktrees and refuses untracked or foreign worktrees, uncollected changes and ignored files. Ignored files are reported separately. Force permits discarding uncollected edits or ignored files of a verified tracked worktree. Missing tracked worktrees have their individual registrations removed. Foreign worktrees are never removed.
- Agent runs use their own process groups, killed on every exit path, including normal completion, timeouts and interruptions (SIGINT, SIGTERM and SIGHUP). The agent is reaped before the checks. A descendant that starts its own session escapes the group kill and may outlive the run; `b3` reports this (`DETACHED_PROCESS`) when it holds the output open. Invalid UTF-8 in its output is replaced. Agent runs and Claude scope checks compare HEAD, branches, tags, the stash, working tree, index changes, selected ignored credentials, and Git config, hooks and info files. Ignored key files in dependency folders are not compared. These snapshots cannot see reverted or later writes, identify the writer or prevent tampering.
- Agent output is treated as untrusted data and is never executed.
- Briefs that look like they contain credentials are refused (exit 3). Codex receives the brief via stdin, agy via a temporary mode-0600 file whose absolute path appears in the process list. The respective provider receives the brief and files the agent reads.
- `gates` runs the project's own test command, including `test_cmd` from `.3brains.json`, in a shell. This is project code, like an `npm test` script.
- Network-dependent gates are off unless `B3_ALLOW_NETWORK_AUDIT=1`.

## Handling logs and run data

**Run retention defaults to 30 days.** Each run deletes older transcripts (named like `20260101T123456-a1b2c3.out` in `.3brains/runs/`) and older patches in `.3brains/patches/` whose worktree is no longer tracked. `B3_KEEP_RUNS_DAYS` changes the number of days; `0` or a negative value keeps both, and an invalid value means 30. A temporary `.brief` copy left by a killed run is deleted after one day, whatever the setting. The run log and your own briefs stay until you remove them.

Recognised secret patterns are redacted from new transcripts and limit diagnostics. Arbitrary secrets, source code and personal data can remain. Review and redact before sharing. Text hooks cannot inspect operations inside scripts, interpreters or MCP tools. Session-specific agy denies depend on CLI support and user arguments.

## Installing safely

Plugins can run commands on your machine. Read the code before installing, pin to a tagged release, and review `hooks/hooks.json` and `scripts/` after each update.
