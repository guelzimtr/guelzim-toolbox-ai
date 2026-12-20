# Security Policy

## Supported versions

Only the latest tagged release of each plugin receives security fixes.

## Reporting a vulnerability

Do not open a public issue for a vulnerability.

Use GitHub private vulnerability reporting: **Security** tab of this repository, then **Report a vulnerability**. Include the plugin and version (`b3 version`), affected files, a reproduction, and the impact you see.

You can expect an acknowledgement within 7 days and a status update within 30 days. This is a best-effort, single-maintainer project: there is no bug bounty and no guaranteed fix timeline. Coordinated disclosure is appreciated; please allow a fix to ship before publishing details.

## Scope

In scope:
- The guard hook (`scripts/guard.py`) being bypassed: a commit, push, tag, deploy, secret-path write or write outside the declared roots getting through while a run is active.
- `b3 run` leaking credentials, accepting a brief it should refuse, or running with broader permissions than documented.
- `agy-permissions` writing rules broader than documented, or corrupting the agy settings file.
- Path traversal, command injection or unsafe handling of untrusted agent output in `scripts/`.
- Patch collection or apply (`split`) writing outside the intended worktree or repo.

Out of scope:
- Behavior of the third-party `codex`, `agy` or Claude Code tools themselves. Report those upstream.
- Prompt injection that requires the user to knowingly grant extra permissions.
- The documented limits: the guard is inactive when no run is active, prefix allow rules cannot block every flag (for example `git diff --output=`), and `--with-readers` deliberately allows `cat`, `head` and `tail`, which can read any file including secrets.

## Design notes for reviewers

- Nothing commits, pushes or deploys. The guard enforces this only while `.3brains/guard.json` exists and is unexpired (4 hours).
- Agent output is treated as untrusted data and is never executed.
- Briefs that look like they contain credentials are refused (exit 3).
- Network-dependent gates are off unless `B3_ALLOW_NETWORK_AUDIT=1`.

## Handling logs and run data

`.3brains/runs/` holds full agent transcripts and may contain source code or secrets the agents saw. It is git-excluded. Redact it before attaching to an issue or report.

## Installing safely

Plugins can run commands on your machine. Read the code before installing, pin to a tagged release, and review `hooks/hooks.json` and `scripts/` after each update.
