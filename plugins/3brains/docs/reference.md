# Reference

[Back to the 3brains guide](../README.md)

You normally use the slash commands and never call `b3.py` yourself. This page is for debugging, scripting and contributing. [Troubleshooting](troubleshooting.md) shows how to find the script. Run it from the target repository; `python3 "$B3" <command> --help` lists the options.

- [Slash commands](#slash-commands)
- [b3.py commands](#b3py-commands)
- [run: call Codex or agy](#run)
- [gates: tests and checks](#gates)
- [split: parallel worktrees](#split)
- [guard, limits and agy access](#guard-limits-and-agy-access)
- [Environment variables](#environment-variables)
- [Runtime files](#runtime-files)

## Slash commands

| Command | Purpose |
|---|---|
| `/3brains:3brains [--lite] [--fast\|--careful] [--split\|--codex\|--claude] <task>` | Run a task. Full mode unless `--lite` is given; `--fast` and `--careful` apply to lite mode |
| `/3brains:3brains-lite [--fast\|--careful] [--split\|--codex\|--claude] <task>` | The same workflow in lite mode |
| `/3brains:3brains-setup [--with-readers]` | Allow read-only commands in agy and test them |
| `/3brains:3brains-doctor` | Check the tools, agy access and the plugin |

## b3.py commands

| Command | Purpose |
|---|---|
| `run` | Call Codex or agy and check the result |
| `scope` | Record or compare a named working-tree baseline |
| `gates` | Run tests, lint and security checks |
| `review-diff` | Write what changed since the last review of a task |
| `split` | Create, collect, apply and clean parallel worktrees |
| `guard` | Turn the guard on or off, or show its state |
| `limits` | Show, check, record or clear usage limits |
| `runlog` | Summarise agent runs, or add an entry |
| `setup-agy` | Add the agy rules and test them |
| `agy-permissions` | Check, apply or print the agy rules without a test call |
| `doctor` | Check the installation; `--probe` adds a small real agy call |
| `classify` | Show how an error text is classified |
| `version` | Print the version |

## run

```sh
python3 "$B3" run codex --brief brief.md --mode implement --effort medium --files "src/,tests/"
python3 "$B3" run agy --brief brief.md --mode plan --effort high
```

| Option | Meaning |
|---|---|
| `--brief` | File with the instructions. Required. The file itself cannot be a symlink |
| `--mode` | `implement` (default), `remediate`, `review` or `plan`. Codex can write only in `implement` and `remediate`; in `review` and `plan` its sandbox is read-only, any change is a violation and a reply is required. agy always plans |
| `--effort` | `low`, `medium` (default) or `high`. Sets the timeout, and the reasoning effort for Codex |
| `--files` | Comma-separated scope: folders ending in `/`, files or patterns. A bare directory includes descendants. `*` stays within a component and `**` spans directories. Omitting it allows ordinary writing-run paths |
| `--workdir` | Directory to run in. Default: the current one |
| `--timeout` | Seconds per attempt, instead of the default for the effort level |

The output starts with `KEY: value` lines. The agent's reply, if there is one, follows after `---`.

| `STATUS` | Exit | Meaning | What to do |
|---|---:|---|---|
| `OK` | 0 | The agent finished. Check for an unverified scope outside Git | Review the changes |
| `REFUSED` | 3 | The brief looks like it contains credentials, or the round is above the limit of the task. The agent was not called | Follow `REASON`. See [Review rounds](#review-rounds) |
| `LIMIT_REACHED` | 10 | The agent is at its usage limit | Wait until `RESET_AT` or use the substitute |
| `TRANSIENT_FAILED` | 11 | A temporary error continued, or a retry was not safe | Check for partial changes, then retry |
| `ERROR` | 12 | The CLI failed, timed out or is missing, or the changes could not be checked | Read `RAW` and `NOTE` |
| `EMPTY_OUTPUT` | 12 | agy, or a Codex review or plan, ended without a reply | Retry once |
| `PREAMBLE_ONLY` | 12 | agy only announced what it would do | Retry once |
| `NO_PLAN_BODY` | 12 | agy only named a plan file | Retry once |
| `SCOPE_VIOLATION` | 13 | Unexpected edits, a protected change, or a moved HEAD, branch or tag | Review those changes |
| `PERMISSION_DENIED` | 15 | A command was denied and there was no reply | Fix the permissions, then retry |

If `b3` itself is stopped by SIGTERM or SIGHUP, it exits with 128 plus the signal number.

Other fields:

| Field | Meaning |
|---|---|
| `CHANGED_FILES` | Paths changed during the run. Named `PARTIAL_STATE` when the run hit a limit |
| `SCOPE_VIOLATION` | The changed files that are outside the scope |
| `HEAD_MOVED` | The branch or commit changed |
| `REFS_MOVED` | Names of the branches, tags or stash that were created, moved or deleted |
| `IGNORED_CHANGED` | Ignored files that changed, for information only. See [Scope](#scope) |
| `SCOPE_CHECK: UNVERIFIED` | The changes could not be checked, for the reason given, or the run was interrupted. Edits may exist: inspect the working tree |
| `DETACHED_PROCESS` | A process from the run may still be running and writing |
| `RESET_ESTIMATED: true` | `RESET_AT` is a default, not a time given by the provider |
| `OUTPUT_FILE` | The redacted transcript |

## Scope

```sh
python3 "$B3" scope start --files "src/*.py,tests/" --name feature
python3 "$B3" scope check --name feature
```

Both commands accept `--workdir` and default to the name `default`. Start requires a nonempty scope or explicit `--read-only`. Starting replaces that name. Repeated checks compare against the same baseline in `scopes.json`. Names use the split slice syntax. Exit 12 indicates missing, damaged or unverifiable state. Exit 13 indicates a violation. Inspect `CHANGED_FILES`, `HEAD_MOVED`, `REFS_MOVED` and `SCOPE_VIOLATION`.

Every agent run checks the working tree, including previously dirty files, staged changes, the commit and the symbolic branch. Any detected change during an agy run or a Codex review or plan returns 13. A writing run may change files in scope. These changes always violate the scope, whatever `--files` says:

- moving HEAD (`HEAD_MOVED`), or creating, moving or deleting a branch, a tag or the stash (`REFS_MOVED`);
- Git's config, hooks, `info/exclude` and `info/attributes`;
- hooks from `core.hooksPath` that are outside the repository or ignored by git. Other hook files in the repository follow the scope like any file;
- ignored credentials.

The report lists paths and ref names, never contents. Another process, or a commit of your own during the run, can cause a violation. A `git fetch` during the run does not: tags it brought are listed as `NEW_TAGS`, without a violation. A tag counts as fetched if a fetch ran in the meantime and it was listed there or points to a commit on a remote branch. A tag made by hand on such a commit, during a run with a fetch, looks the same, and so does one fetched from a copy of the repository. Check `NEW_TAGS`; `split` reports it as `new_tags`. Inspect the diff before retrying.

Ignored names include `.env` and its variants except example, sample, template and dist, extensionless credentials and credentials data files, key files and protected rc files. Ignored key and certificate files (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`) inside `node_modules`, `.venv`, `venv`, `site-packages`, `vendor` or `target` do not count, because installed packages contain them. The same names count in submodules and untracked nested repositories, up to four levels deep, but not in a repository inside an ignored folder: its files only appear in the list below. Other ignored files never fail the check: changed ones are listed as `IGNORED_CHANGED`, by name only. That list leaves out dependency and cache folders and `.3brains/`, shows at most 50 names and looks at no more than 2000 files or 1.5 seconds. A `NOTE` says when it was cut short or failed.

A dirty submodule or an untracked nested repository is reported as one path when its commit or its changed files differ. Large ones are compared in part by file size and time, so a change that keeps both is missed there. Comparing two snapshots cannot solve three things: edits undone before the check, writes that happen after it, and deliberate tampering with the checker. It also cannot tell who made a change. They never roll back edits.

Writing runs and scope start renew an active guard using its original duration (four hours for older state), preserving longer expiry, commit permission and roots. `GUARD` reports active, off, expired or unsafe. Only an active guard is renewed.

A read-only call outside Git can return OK with `SCOPE_CHECK: UNVERIFIED`. A failed final check returns exit 12. Read-only changes take precedence over provider failures. The wrapper suppresses retries after a detected change.

## gates

```sh
python3 "$B3" gates
python3 "$B3" gates --only tests,secrets
python3 "$B3" gates --test-cmd "make check"
```

| Gate | Runs | When |
|---|---|---|
| `tests` | The project's tests | A test command is set or detected |
| `lint` | `ruff`, `shellcheck`, `golangci-lint`, `eslint` | The tool is installed and matching files exist. Python and shell files are found in subfolders too, but not in ignored or dependency folders such as `node_modules`. If no linter ran, `detail` says why |
| `secrets` | Built-in patterns, plus `gitleaks` | Always; `gitleaks` if it is installed |
| `sast` | `semgrep` | Installed, and `B3_SEMGREP_CONFIG` is set |
| `audit` | `pip-audit`, `npm audit`, `govulncheck` | `B3_ALLOW_NETWORK_AUDIT=1` |
| `routing` | Checks that Codex took part in implementing a class M or L task and agy in planning a class L task, or that the agent was limited, or that a reason is recorded with `runlog route`. It does not see whether the agent finished, or who did later rounds or other slices | With `--task` |

The result is JSON with `status`, `failed`, `skipped` and `results`:

| `status` | Exit | Meaning |
|---|---:|---|
| `PASS` | 0 | Nothing failed. The test command succeeded, or tests were left out with `--only` |
| `FAIL` | 1 | At least one gate failed |
| `INCOMPLETE` | 16 | Nothing failed, but no tests ran, some test files could not run, or every requested gate was skipped |
| `REFUSED` | 3 | The round is above the limit of the task. No gate ran |

An unknown name in `--only`, or an invalid `.3brains.json`, is an error (exit 12). Skipped lint, SAST and audit gates are listed but do not make the result incomplete when another gate ran.

**Test commands.** `--test-cmd` selects a single command. Otherwise `b3` looks for `test_cmd` in the working directory's `.3brains.json`, then at the repository root. The configured command runs in the directory containing that file.

Without an override, `b3` runs every detected suite, even after a failure. It checks for an npm test script, Python tests (pytest or unittest), `go.mod` and `Cargo.toml`. A lone `pyproject.toml` triggers Python detection only when no other suite or Makefile test target exists. `make test` runs only as a fallback. If another suite takes precedence, a note explains how to select the Makefile target.

Recognised secrets in the output of tests and tools are redacted before it is shortened.

The single `tests` result lists each suite's status and output tail when several run. Any failure wins. Otherwise a suite with zero tests or unavailable tests makes the gate incomplete.

`b3` recognises zero tests in pytest, unittest, Go, Cargo and Node output. For other commands it can only trust the exit code. The result then has a `note` that says the output does not show whether any test ran.

The wrapper rejects a symlink at the final `.3brains.json` path. Review the configured shell command before running tests.

**Secrets.** The built-in scan reads each changed regular file in full, including untracked files anywhere in the repository. It also scans changed staged regular blobs by object ID. A distinct or otherwise skipped staged copy is marked `(staged)`. It skips symlinks and files containing a NUL in the first 8 KiB. Each finding gives the repository-relative path, line number and rule ID. The first 50 distinct findings appear in sorted order with a count of the rest. Git errors and unreadable files fail the gate.

## split

```sh
python3 "$B3" split create --slices api ui
python3 "$B3" split collect --slice api --files src/api/
python3 "$B3" split collect --slice ui --files src/ui/
python3 "$B3" split apply --patches .3brains/patches/api.patch .3brains/patches/ui.patch
python3 "$B3" split clean
```

Each part gets a worktree beside the repository, named `<repository>-wt-<part>`, at the current commit. `collect` prints the path of the patch it wrote. [Safety](safety.md#safe-to-repeat) lists what happens when you repeat a step.

| Exit | Meaning |
|---:|---|
| 0 | Done, or nothing left to do |
| 3 | `clean` refused: edits not collected, ignored files, or a worktree the plugin did not create |
| 12 | Invalid name, missing patch, unsupported repository, no recorded state of the main checkout, or another error |
| 13 | `collect` found files outside the scope, or the main checkout changed (`MAIN_CHANGED`) |
| 14 | Conflict: `create` found an unusable worktree, or the patches overlap or do not apply |

**The main checkout must not change.** `create` records its state, and `create` and `apply` refuse with `MAIN_CHANGED` when a file, the commit, a branch or Git's settings changed since then. Edits that were there before `create` do not count. A successful `apply` records the new state. Inspect the reported paths. If you made the change yourself, repeat the command with `--accept-main`. The same option helps with a split started by an older version, or a patch applied after `clean`, where no state is recorded.

## guard, limits and agy access

```sh
python3 "$B3" guard on --write-root "$PWD" --ttl-min 240
python3 "$B3" guard on --allow-commit                       # allow commits, never pushes
python3 "$B3" guard off

python3 "$B3" limits status
python3 "$B3" limits check codex                            # exit 10 if limited
python3 "$B3" limits record codex --seconds 3600 --scope daily
python3 "$B3" limits clear codex
python3 "$B3" limits next                                   # earliest reset time

python3 "$B3" agy-permissions check                         # exit 1 if rules are missing
python3 "$B3" agy-permissions apply --with-deny             # also deny push, commit, rm -rf and sudo
```

[Safety](safety.md#the-guard) explains what the guard blocks.

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `CODEX_MODEL` | Codex default | Model passed to Codex |
| `B3_AGY_EXTRA_ARGS` | none | Extra arguments for agy, for example `--effort high` |
| `B3_AGY_SETTINGS` | `~/.gemini/antigravity-cli/settings.json` | agy settings file that setup reads and updates |
| `B3_TIMEOUT_SCALE` | `1` | Multiplies the default timeouts |
| `B3_RETRY_DELAY` | `30` | Seconds before the retry after a temporary error |
| `B3_MAX_OUT` | `60000` | Characters of a plan or review shown to Claude |
| `B3_MAX_OUT_IMPLEMENT` | `3000` | Characters shown from the end of a Codex run that writes code |
| `B3_KEEP_RUNS_DAYS` | `30` | Days to keep transcripts and patches of removed worktrees. `0` keeps them |
| `B3_SEMGREP_CONFIG` | none | Path to a local semgrep ruleset. Enables SAST |
| `B3_ALLOW_NETWORK_AUDIT` | off | `1` allows dependency audits, which use the network |

## Runtime files

**Run retention defaults to 30 days.** Each run deletes older transcripts (named like `20260101T123456-a1b2c3.out` in `.3brains/runs/`) older patches in `.3brains/patches/` whose worktree is no longer tracked, and older task folders in `.3brains/reviews/`. `B3_KEEP_RUNS_DAYS` changes the number of days; `0` or a negative value keeps them all, and an invalid value means 30. A temporary `.brief` copy left by a killed run is deleted after one day, whatever the setting. The run log and your own briefs stay until you remove them.

agy gets fixed headless rules and an absolute path in its prompt. It must read the complete private 0600 brief with its built-in viewer. The brief is the only file in a private folder `.3brains/runs/<run id>.brief/` of the main checkout, which `--add-dir` opens to agy, so that runs from a linked worktree can read it too. The wrapper removes the folder on exit. A 10-second `agy --help` check enables `--add-dir` and a per-session deny list through `--settings` when supported. A NOTE explains missing support or a caller-supplied `--settings` via `B3_AGY_EXTRA_ARGS`. The session rules leave user settings alone.

All of these are in `.3brains/` in the target repository, which git ignores:

| Path | Content |
|---|---|
| `briefs/` | Instructions written for the agents |
| `runs/<id>.out`, `runs/runs.jsonl` | Redacted agent output and one log line per run |
| `patches/` | Patches collected from split worktrees |
| `reviews/<task>/` | Snapshots and diffs written by `review-diff`. They contain source code |
| `limits.json` | Known usage limits |
| `scopes.json` | Named scope baselines, including file fingerprints |
| `guard.json` | Guard state and expiry |
| `worktrees.json` | Worktrees created by `split` |
| `agy_probe_ok` | Marks that agy access was tested with the current settings |
| `.lock` | Lock used while the state files are updated |

In `runs/runs.jsonl`, each started run records `timed_out` as `true` if the last attempt exceeded its timeout and `false` otherwise, including when the agent itself exits 124.

## Review rounds

A task allows a limited number of rework rounds: three, or one when it was created with `--lite`. Round 0 is the first implementation. Above the limit, `run`, `gates`, `scope start` and `review-diff` with `--task` and `--round` refuse with exit 3. `runlog review` always records the verdict, and says so when the limit is reached with changes still required.

After the user agrees to continue, allow more rounds. This is recorded in the run log:

```sh
python3 "$B3" runlog extend --task ID --rounds 1
```

Calls without `--task` have no limit.

`review-diff` keeps later reviews small. Call it before each review:

```sh
python3 "$B3" review-diff --task ID --round 0   # first review: records the state
python3 "$B3" review-diff --task ID --round 1   # writes what changed since round 0
```

The JSON result names the `diff` file, the changed `files` and the files `omitted` because their names suggest a secret. Untracked ones among them are never stored, and recognised credentials in the diff are redacted. It compares the whole repository, with new and committed files, and leaves the index and the repository's own objects alone. Edits inside a submodule or nested repository do not appear. Changes by anyone else since the last review appear too.

## Measuring a task

Create a task after sizing. Use the returned ID in place of ID below. Full mode uses L.

```text
b3 runlog task --class S|M|L [--lite]
b3 runlog route --task ID --role planner|implementer --reason user|no-code|unavailable|split|other [--detail TEXT]
b3 run codex --brief brief.md --task ID --round 0
b3 gates --task ID --round 0
b3 runlog review --task ID --verdict APPROVED|APPROVED_WITH_COMMENTS|CHANGES_REQUIRED --round N [--blocking N]
b3 runlog usage --task ID --role implementer|reviewer|planner|orchestrator --tokens N [--duration N] [--model sonnet|opus|haiku|fable] [--effort low|medium|high] [--round N] [--continued] [--name NAME]
b3 runlog outcome --task ID --result accepted|rejected|reverted
b3 runlog cost
b3 runlog summary
b3 runlog add --kv event=failover
```

`runlog task` prints the `planner` and `implementer` for the class and the current state of Codex and agy in `agents`. `runlog route` records that Claude took one of these roles; `other` and `unavailable` need a one-line `--detail`. The cost report counts such tasks as `claude_routes`.

Both agents and gates accept optional task IDs and rounds (0–99, default 0). Unknown or malformed IDs exit 12 before execution. Other numbers are integers from 0 through 999999999999. Log Claude usage only from Agent tool reports, with optional duration in seconds. Record the user's decision when known. The last outcome wins.

Each started run records task and class when linked, round, input_chars (brief length), output_chars (stdout before redaction across attempts), attempts, limit_hit, duration_s including retry delays but, on Linux, not the time a computer sleeps, and files_changed when verified. Codex's final “tokens used” pair supplies reported tokens. Otherwise each attempt estimates one token per four brief and output characters rounded up. The sum is estimated if any attempt needed estimation. **Estimates are a lower bound** because they exclude files the agent reads. Gates store status and failed and skipped gate names.

When you continue a Claude agent instead of starting a new one, the reported count includes its earlier work. Log it with `--continued`: cost then counts only the increase over the previous entry with the same task, role and name. Use `--name` when several agents share a role, as in a split run. `reviews` in the cost report separates first reviews (round 0) from later ones, per agent.

Cost groups tasks by class and runs by agent, including unlinked runs in unknown. Rework sums each task's highest round. Gate failures count FAIL events. Per accepted change divides each agent's reported tokens, estimated tokens and seconds for all accepted, rejected and reverted tasks by the number accepted in that class. A class with no acceptances returns null. Missing measurements are null and available figures can be partial. Check missing for unfinished tasks excluded from this calculation, gaps in Claude usage, gates and reviews, unlinked or unmetered runs and unreadable lines. Compare agents separately because their tokens have different meanings. Summary counts readable objects and retains the agent status and failover breakdown.
