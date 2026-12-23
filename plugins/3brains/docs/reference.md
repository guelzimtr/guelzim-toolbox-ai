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
| `run` | Call Codex or agy with a brief and check the result |
| `gates` | Run tests, lint and security checks |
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
| `--mode` | `implement` (default), `remediate`, `review` or `plan`. It selects the Codex sandbox; agy always plans |
| `--effort` | `low`, `medium` (default) or `high`. Sets the timeout, and the reasoning effort for Codex |
| `--files` | Comma-separated scope: folders ending in `/`, files or patterns. Without it, every path is in scope |
| `--workdir` | Directory to run in. Default: the current one |
| `--timeout` | Seconds per attempt, instead of the default for the effort level |

The output starts with `KEY: value` lines. The agent's reply, if there is one, follows after `---`.

| `STATUS` | Exit | Meaning | What to do |
|---|---:|---|---|
| `OK` | 0 | The agent finished and the scope check passed | Review the changes |
| `REFUSED` | 3 | The brief looks like it contains credentials. The agent was not called | Remove them |
| `LIMIT_REACHED` | 10 | The agent is at its usage limit | Wait until `RESET_AT` or use the substitute |
| `TRANSIENT_FAILED` | 11 | A temporary error continued, or a retry was not safe | Check for partial changes, then retry |
| `ERROR` | 12 | The CLI failed, timed out or is missing, or the changes could not be checked | Read `RAW` and `NOTE` |
| `EMPTY_OUTPUT` | 12 | agy or a Codex review ended without a reply | Retry once |
| `PREAMBLE_ONLY` | 12 | agy only announced what it would do | Retry once |
| `NO_PLAN_BODY` | 12 | agy only named a plan file | Retry once |
| `SCOPE_VIOLATION` | 13 | Codex changed files outside the scope, or the current commit changed | Review those changes |
| `PERMISSION_DENIED` | 15 | A command was denied and there was no reply | Fix the permissions, then retry |

If `b3` itself is stopped by SIGTERM or SIGHUP, it exits with 128 plus the signal number.

Other fields:

| Field | Meaning |
|---|---|
| `CHANGED_FILES` | Files changed during a Codex run that writes code. Named `PARTIAL_STATE` when the run hit a limit |
| `SCOPE_VIOLATION` | The changed files that are outside the scope |
| `HEAD_MOVED` | The current commit changed during the run |
| `SCOPE_CHECK: UNVERIFIED` | The changes could not be checked. Inspect the working tree |
| `DETACHED_PROCESS` | A process from the run may still be running and writing |
| `RESET_ESTIMATED: true` | `RESET_AT` is a default, not a time given by the provider |
| `OUTPUT_FILE` | The full output of a successful run |

## gates

```sh
python3 "$B3" gates
python3 "$B3" gates --only tests,secrets
python3 "$B3" gates --test-cmd "make check"
```

| Gate | Runs | When |
|---|---|---|
| `tests` | The project's tests | A test command is set or detected |
| `lint` | `ruff`, `shellcheck`, `golangci-lint`, `eslint` | The tool is installed and matching files exist |
| `secrets` | Built-in patterns, plus `gitleaks` | Always; `gitleaks` if it is installed |
| `sast` | `semgrep` | Installed, and `B3_SEMGREP_CONFIG` is set |
| `audit` | `pip-audit`, `npm audit`, `govulncheck` | `B3_ALLOW_NETWORK_AUDIT=1` |

The result is JSON with `status`, `failed`, `skipped` and `results`:

| `status` | Exit | Meaning |
|---|---:|---|
| `PASS` | 0 | Nothing failed. The test command succeeded, or tests were left out with `--only` |
| `FAIL` | 1 | At least one gate failed |
| `INCOMPLETE` | 16 | Nothing failed, but no tests ran, some test files could not run, or every requested gate was skipped |

An unknown name in `--only`, or an invalid `.3brains.json`, is an error (exit 12). Skipped lint, SAST and audit gates are listed but do not make the result incomplete when another gate ran.

**Test command.** `b3` uses the first match:

1. `--test-cmd`
2. `test_cmd` in `.3brains.json`, in the working directory or else in the repository root. It runs in a shell, in the folder that holds the file
3. `npm test`
4. `pytest`, or `unittest` when pytest is not installed
5. `go test ./...`, `cargo test`, `make test`

`b3` recognises zero tests in pytest, unittest, Go, Cargo and Node output. For other commands it can only trust the exit code. The result then has a `note` that says the output does not show whether any test ran.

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
| 12 | Invalid name, missing patch, unsupported repository or another error |
| 13 | `collect` found files outside the scope |
| 14 | Conflict: `create` found an unusable worktree, or the patches overlap or do not apply |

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
| `B3_SEMGREP_CONFIG` | none | Path to a local semgrep ruleset. Enables SAST |
| `B3_ALLOW_NETWORK_AUDIT` | off | `1` allows dependency audits, which use the network |

## Runtime files

All of these are in `.3brains/` in the target repository, which git ignores:

| Path | Content |
|---|---|
| `briefs/` | Instructions written for the agents |
| `runs/<id>.out`, `runs/runs.jsonl` | Full agent output, and one log line per run |
| `patches/` | Patches collected from split worktrees |
| `limits.json` | Known usage limits |
| `guard.json` | Guard state and expiry |
| `worktrees.json` | Worktrees created by `split` |
| `agy_probe_ok` | Marks that agy access was tested with the current settings |
| `.lock` | Lock used while the state files are updated |
