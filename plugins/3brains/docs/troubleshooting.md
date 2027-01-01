# Troubleshooting

[Back to the 3brains guide](../README.md)

Start with `/3brains:3brains-doctor`. It checks the tools, agy access and the plugin itself, and explains how to fix each warning.

Some fixes below run `b3.py` directly. In a terminal, set its path once, then run it from your repository:

```sh
B3="$(ls ~/.claude/plugins/cache/guelzim-toolbox-ai/3brains/*/scripts/b3.py | sort -V | tail -1)"
python3 "$B3" version
```

If the version is not the one you installed, choose the right folder by hand.

## The guard blocks a command you want to run

The message starts with `3brains guard:`. During a run, this is expected. If the run is over, turn the guard off:

```sh
python3 "$B3" guard status
python3 "$B3" guard off
```

If `.3brains` itself is a symlink, remove the link by hand first.

`inspection timed out` or `could not inspect` means that the command was too long or complex to check: split it, or use literal paths. `cannot verify the write target` means that a variable is unknown: write the path out.

## agy returns nothing or `PERMISSION_DENIED`

agy tried a command that is not on its allow list, and it cannot ask you in a headless run.

1. Run `/3brains:3brains-setup`.
2. If it still fails, run `agy` interactively once to see which command it asks for, then add that exact rule to your agy settings.

Use `--with-readers` only if you accept that agy can then read any file you can read with `cat`, `head` and `tail`.

## `PREAMBLE_ONLY`, `NO_PLAN_BODY` or `EMPTY_OUTPUT`

A short usage-limit banner alone on stdout, or on stderr when stdout is empty, can produce `LIMIT_REACHED` even on exit 0 for agy and Codex review.

The agent ended without a usable answer. For a plan, Claude retries once and then asks you before planning without agy.

## `b3 run` reports `EXIT: 124`

Look for `NOTE: timed out after <N>s; raise --timeout or narrow the brief`. If it appears, give the agent more seconds per attempt with `--timeout` or narrow the brief. A silent timeout leaves `RAW` blank. The agent can also exit 124 on its own.

## An agent is reported as limited, but it works again

`b3` waits for the reset time, which can be an estimate. Clear it:

```sh
python3 "$B3" limits status
python3 "$B3" limits clear codex      # or agy, claude
```

## A real usage limit is reported as `ERROR`

The provider's wording is not recognised yet. Record the limit yourself so the run can continue, then [report the message](../../../CONTRIBUTING.md):

```sh
python3 "$B3" limits record codex --seconds 3600 --scope daily
```

## The `routing` gate fails

Claude did work that belongs to Codex or agy, and no reason is recorded. Let the named agent do it, or record the reason:

```sh
python3 "$B3" runlog route --task <id> --role implementer --reason user
```

Reasons are `user` (you asked for it), `no-code`, `unavailable`, `split` and `other`. The last one and `unavailable` need `--detail`. `runlog cost` counts such tasks as `claude_routes`.

If Codex ran but the reply shows `no files changed`, read the reply: it may have stopped with a question.

## Gates report `INCOMPLETE`

Check each suite in the tests result. A single empty or unavailable suite can make the run incomplete even when another passed. The `detail` field says why. Set the test command for the project in `.3brains.json`, or pass it once:

```sh
python3 "$B3" gates --test-cmd "<command>"
```

## agy cannot read the brief

Since 0.7.1 the folder with the brief is opened to agy with `--add-dir`, also in a linked worktree. If `NOTE` says that `--add-dir` is unavailable, update agy or start it from the main checkout. If `FIX` says that the allow rules are complete, agy asked for another file outside its workspace: name its folder in `B3_AGY_EXTRA_ARGS="--add-dir <folder>"`. An empty, incomplete or permission-denied reply needs investigation. Avoid putting credentials in extra arguments.

**Run retention defaults to 30 days.** Each run deletes older transcripts (named like `20260101T123456-a1b2c3.out` in `.3brains/runs/`) and older patches in `.3brains/patches/` whose worktree is no longer tracked. `B3_KEEP_RUNS_DAYS` changes the number of days; `0` or a negative value keeps both, and an invalid value means 30. A temporary `.brief` folder left by a killed run is deleted after one day, whatever the setting. The run log and your own briefs stay until you remove them.

## The secret gate fails on a test fixture

The built-in scan reports up to 50 locations and rule IDs. It reads each changed text file in full across the repository, so it also finds fake keys that were already there. Check that the match really is fake, then split the string in the source, for example `"AKIA" "ABC..."` in Python.

## `SCOPE_VIOLATION` (exit 13)

Review the paths and HEAD before continuing. A concurrent editor can trigger exit 13, including during review or planning. Check staged changes, ignored credentials, Git configuration, hooks and `.git/info`. `REFS_MOVED` names branches, tags or the stash that changed; your own commit during the run has the same effect. Tags from a `git fetch` are listed as `NEW_TAGS` and are no violation. Use `git diff --cached` for findings marked `(staged)`. A failed final snapshot returns 12. Restore access to Git and inspect partial edits before retrying.

## `split` reports `MAIN_CHANGED` (exit 13)

Something in your main checkout changed while the agents worked in their own worktrees. Nothing was applied. Look at `changed_files`, `head_moved` and `refs_moved`. If the change is yours and should stay, repeat the command with `--accept-main`. If not, find out which agent made it first.

## A round is refused (exit 3)

The task has used all its rework rounds and the reviewer still asks for changes. Look at the open findings first: another round often means the task is too large or the plan is wrong. To continue anyway, run the `runlog extend` command from the message. See [Review rounds](reference.md#review-rounds).

## `split clean` refuses (exit 3)

A worktree contains edits that were not collected, or ignored files such as build output. Look at them first. `split clean --force` deletes them.

## The plugin does not update

```sh
claude plugin marketplace update guelzim-toolbox-ai
claude plugin update 3brains@guelzim-toolbox-ai
```

Restart Claude Code. If it still shows the old version, uninstall the plugin and install it again.

## Still stuck?

[Open an issue](https://github.com/guelzimtr/guelzim-toolbox-ai/issues) with the plugin, `codex` and `agy` versions, your operating system, the command and the redacted error. Never paste credentials or an unredacted transcript.
