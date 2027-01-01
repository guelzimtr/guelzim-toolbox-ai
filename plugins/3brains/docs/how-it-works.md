# How 3brains works

[Back to the 3brains guide](../README.md)

Claude directs the run by following the [protocol](../skills/3brains/references/protocol.md). A script, `scripts/b3.py` (called `b3` below), does the mechanical work: it starts the agents, detects limits, checks changed files, manages worktrees and runs the gates.

## Steps of a run

1. **Baseline.** Claude runs the `doctor` checks and stops if one fails. If agy is needed, it adds any missing read-only rules to the agy settings and tests them. It then reads the project instructions, git status and known usage limits.
2. **Plan.** Claude writes a brief with the objective and file scope, and agy replies with a plan. Claude challenges the plan and trims it if needed. In lite mode, small tasks skip this step and Claude plans medium ones.
3. **Implement.** Claude turns the guard on and hands the brief to Codex or to a Claude agent. In a split run, both work at the same time in separate worktrees.
4. **Gates and review.** Claude runs the tests, lint and security checks on the merged result. The reviewer gets the diff and the gate results. It answers `APPROVED`, `APPROVED_WITH_COMMENTS` or `CHANGES_REQUIRED`.
5. **Remediate and validate.** Blocking findings and failed gates go back to the implementer, once in lite mode and up to three times in full mode. `b3` refuses further rounds until you agree to them. A new reviewer then checks only the open findings and what changed since the last review. Claude then runs the gates again, checks the acceptance criteria and turns the guard off.
6. **Report.** Claude reports what changed, who did it, what was checked or skipped, the remaining risks and how to undo it.

## What happens around each agent call

Before starting Codex or agy, `b3`:

1. scans the brief for likely credentials and refuses to continue if it finds any;
2. checks whether the agent is known to be at its usage limit;
3. records Git state for scope checks. Writing runs also renew an active guard.

While the agent works, `b3` prints short progress lines on stderr. When the agent ends, `b3` stops any child processes left in its group, saves output with matched secrets redacted in `.3brains/runs/<id>.out` and checks the result.

## What Codex does

Codex implements, fixes findings and can stand in as reviewer.

```sh
codex exec --sandbox workspace-write -c 'model_reasoning_effort="<effort>"' -   # implement, remediate
codex exec --sandbox read-only -c 'model_reasoning_effort="<effort>"' -         # review, plan
```

- **Input:** the brief, through stdin. `CODEX_MODEL` adds `-m <model>`.
- **Access:** the Codex sandbox decides what it can touch. `--files` is a separate check made by `b3` afterwards.
- **Check:** after a run that writes code, even a failed one, `b3` compares file contents, the current commit, branches and tags with the state before. It reports changed files, edits outside the scope, any commit and moved refs. It does not undo them.
- **If the state is unknown:** Codex is not started when the state before cannot be recorded. When the state after cannot be checked, the result is an error.

## What agy does

agy writes the plan and is asked not to change files.

```sh
agy --mode plan -p "<fixed instructions and absolute file path>"
```

- **Input:** agy gets fixed headless rules and an absolute path in its prompt. It must read the complete private 0600 brief with its built-in viewer. The brief is the only file in a private folder `.3brains/runs/<run id>.brief/` of the main checkout, which `--add-dir` opens to agy, so that runs from a linked worktree can read it too. The wrapper removes the folder on exit. A 10-second `agy --help` check enables `--add-dir` and a per-session deny list through `--settings` when supported. A NOTE explains missing support or a caller-supplied `--settings` via `B3_AGY_EXTRA_ARGS`. The session rules leave user settings alone.
- **Fixed instructions:** they list the allowed commands, forbid pipes, redirects, chaining and file writes, and ask for the whole plan in the reply. In a headless run, a command outside the list can end the run without output.
- **Access:** plan mode and your agy settings decide what it can do. A detected write returns exit 13. Outside Git, read-only calls report `SCOPE_CHECK: UNVERIFIED`. A failed post-run snapshot returns 12.
- **Check:** `b3` rejects permission errors, empty replies, short replies that say the brief could not be read, replies that only announce a plan and replies that only name a plan file.

`/3brains:3brains-setup` adds these commands to the allow list in your agy settings. Rules you already had stay in place:

- **git:** `status`, `diff`, `log`, `show`, `ls-files`, `blame`, `rev-parse`, `describe`, `shortlog`, `worktree list`
- **files:** `ls`, `pwd`, `tree`, `wc`, `stat`, `file`, `which`, `grep`, `cut`, `nl`, `diff`, `du`, `basename`, `dirname`, `realpath`, `readlink`

These are prefix rules with no path limit, so `grep` or `cut` can read any file you can read, and an option such as `git diff --output=` can write one. `--with-readers` also allows `cat`, `head` and `tail`.

**Run retention defaults to 30 days.** Each run deletes older transcripts (named like `20260101T123456-a1b2c3.out` in `.3brains/runs/`) and older patches in `.3brains/patches/` whose worktree is no longer tracked. `B3_KEEP_RUNS_DAYS` changes the number of days; `0` or a negative value keeps both, and an invalid value means 30. A temporary `.brief` copy left by a killed run is deleted after one day, whatever the setting. The run log and your own briefs stay until you remove them.

## Timeouts and retries

| Effort | Codex | agy |
|---|---:|---:|
| low | 10 min | 3 min |
| medium | 20 min | 7 min |
| high | 40 min | 15 min |

After a transient failure, the wrapper retries once after 30 seconds only if the snapshot is verifiable and unchanged and the first attempt left no detected detached process.

If a process escapes the agent's group and keeps its output open, `b3` waits at most 5 seconds, keeps the agent's real result and prints `DETACHED_PROCESS`. That process may still be running and changing files.

## Usage limits and failover

`b3` recognises a limit from the provider's own wording near the end of the output. Failed tests, tracebacks and source lines that mention a limit are ignored. A limit message also wins over an earlier permission error. It then stores the limit in `.3brains/limits.json` and does not call that agent again until the reset time. If the message gives no usable time, `b3` assumes 1 hour, or 24 hours for a weekly limit, and prints `RESET_ESTIMATED: true`.

| Role | First choice | Substitute |
|---|---|---|
| Plan | agy | Claude |
| Implement | Codex or `claude-developer` | The other one |
| Review | `security-reviewer` | Codex, read-only |

The substitute continues from the existing changes. If both are at their limit, the run stops with your files intact and reports the earliest reset time.

## Split runs

A split needs at least two parts with no files in common and an agreed interface between them.

1. `b3` creates one worktree per part, in a folder beside your repository named `<repository>-wt-<part>`. Each starts from your last commit. No branch is created.
2. Codex and Claude each work in their own worktree. Do not edit your main checkout in the meantime: `b3` records its state and refuses to apply the patches if it, a branch or the shared git settings changed.
3. `b3` collects each part as a patch and checks its files against the agreed scope.
4. It applies the patches together. If they overlap or do not apply, nothing is applied and one agent redoes that part.
5. It removes the worktrees, unless they contain edits that were not collected.
