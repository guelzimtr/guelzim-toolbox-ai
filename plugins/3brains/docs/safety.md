# Safety

[Back to the 3brains guide](../README.md)

3brains reduces the risk of agents damaging a repository or publishing something by mistake. It is not a sandbox, and it does not protect you from a malicious agent or repository.

| Protection | Prevents or detects | When it applies |
|---|---|---|
| Guard hook | Prevents commits, pushes, deploys and writes to protected files | Tool calls by Claude and its agents while the guard is on |
| Scope check | Detects edits outside the agreed files, and commits | After every agent run and at Claude scope checks |
| Codex sandbox | Limits what Codex can write | Every Codex run; enforced by the Codex CLI |
| agy permissions | Limit the commands agy can run | Every agy run; enforced by the agy CLI |
| Credential scan | Refuses briefs that look like they contain secrets | Before every Codex or agy call |

The guard does not see commands that Codex and agy run inside their own processes.

## The guard

Claude turns the guard on before code is written and off at the end of the run. Writing runs and scope start extend an active guard. The default duration is four hours from the latest renewal. Long individual calls can outlast it. To turn it off yourself, see [Troubleshooting](troubleshooting.md#the-guard-blocks-a-command-you-want-to-run).

While it is on, it blocks:

- **git history:** `commit`, `cherry-pick`, `am`, `merge`, `pull`, `rebase` and `revert`, unless you authorised commits;
- **refs and publishing:** `git push`, tag creation/deletion, `git update-ref`, `git filter-branch`, branch deletion, force, move or forced copy, and deploy or publish commands including `kubectl apply`, `terraform apply`, `docker push`, `npm publish`, `pnpm publish`, `yarn publish`, `yarn npm publish` (including workspaces) and `twine upload`. Commit permission leaves these blocks in place;
- **GitHub:** while the guard is on, `gh` uses a read-only allow list. It allows bare groups, help, version, search, status, `pr view/list/diff/checks/status`, `issue view/list/status`, `repo view/list`, `run view/list/watch`, `workflow view/list`, `release view/list`, `label list`, `gist view/list` and `auth status` without `--show-token` or `-t`. Help and list aliases (`-h` and `ls`) are allowed. Other commands, including `auth token`, are blocked. `gh api` allows only GET, requires an explicit GET with fields and blocks `--input`;
- **discarding work:** `git reset --hard`, `git clean -f`, `git restore`, `git stash`, forced checkouts and similar;
- **remote code:** `curl` or `wget` piped into a shell;
- **Git settings and refs:** configuration writes, remote mutations, fetches into local branches, reflog expiry and deletion, `git prune`, immediate garbage collection and selected command-line overrides. The hook looks up unfamiliar Git subcommands as aliases and inspects both Git and shell expansions. It blocks malformed or recursive aliases;
- **secret reads:** Read, Grep paths and globs, Bash file arguments, input redirects and git objects such as `HEAD:.env` that name credentials. The hook also blocks common curl and wget file uploads, including `curl -T file`, `curl -F x=@file`, `curl -d @file` and `wget --post-file=file`, and `scp` or `rsync` to a remote host. Examples include `.env`, `.env.local`, `credentials.json`, private keys, `.ssh`, `.aws` and `.gnupg`. The hook checks the supplied path and symlink destination. It permits ordinary reads outside the repository, and `.git/HEAD`. The names `.env.example`, `.env.sample`, `.env.template`, `.env.dist` and source files such as `credentials.py` are allowed;
- **protected writes:** secrets, Git internals, `.3brains.json` (which can set the gate command) and state controls including `.3brains/guard.json` and `.3brains/scopes.json`. Direct file operations require a valid path. Bash checks include redirects, copy and transfer destinations, download outputs, permission changes and common in-place editors. Recursive removal, moving away, `rsync --delete` and `find` with `-delete` or `-exec rm` cannot target a write root or its ancestors, unless `find` has a real name filter. Type, age and depth options, negated names, patterns that match everything and names in another `-o` branch are not real filters. Commands after `find -exec` are checked with the paths they would get, so an unfiltered `find . -type f -exec sed -i ...` is refused in a repository root unless it leaves out `.git` and any protected `.3brains` state. The guard checks the starting directory and write roots below it for a `.3brains` symlink or a `.3brains` directory containing `guard.json`, `limits.json`, `worktrees.json`, `scopes.json` or `.lock`. For example, use `find . -type f -not -path '*/.git/*' -not -path '*/.3brains/*' -exec sed -i s/a/b/ {} +` or prune both directories. The guard checks each action against the directory entries themselves and their contents. A linked worktree has a regular file at `.git`, so exclude the entry itself too. Match the paths printed from your starting point. For example, `./.git/*` works from `.` and `*/.git/*` also works from an absolute path. Every branch that can reach the action must exclude the protected paths. The guard relies on pruning only when it knows the minimum depth and the directory or an ancestor is certain to run `-prune`. A test such as `-type f` before the prune can prevent it. The last `-mindepth` and `-maxdepth` apply to the whole search, counting from zero at the starting path. Below the minimum depth even `-prune` is skipped. With `-depth`, `-d` or `-delete`, traversal visits children first, so pruning has no effect. `-maxdepth 0` and `-maxdepth 1 -type f` keep actions away from the contents of both directories. Even with both exclusions, unfiltered writes can still reach secrets such as `.env`. A name filter that matches a state file also reaches it, for example `find . -name '*.json' -exec sed -i ...`;
- **other locations:** writes outside the repository and declared split worktrees. Bash may also write to standard device streams and the system temporary directory.

The hook inspects common shell wrappers, shell command strings and package launchers such as `npm exec`, `npx`, `pnpm exec` and `yarn workspace ... exec`. It resolves simple assignments, environment variables, the tracked working directory and plain `$(mktemp)` or `$(mktemp -d)`. It resolves `$(git rev-parse --show-toplevel)` in the tracked folder, including inside double quotes and assignments. The substitution stays unresolved if Git fails, the folder or shell state is unknown, a Git discovery variable is present or mentioned, or the command assigns `PATH` or a `GIT_*` variable, mentions `PATH` other than as `$PATH`, uses `hash` with an option other than `-r`, or defines a function or alias named `git`. Use a literal path when the guard cannot resolve a write target. Only `mkdir` may have an unresolved part in its target, because an empty folder destroys nothing. Its known parts and the current folder are still checked. It refuses write commands behind `xargs`, whose targets come from another program, with [one exception](#git-ls-files-and-xargs), and relative writes after `cd -` or `popd` when it does not know that folder. It checks brace alternatives, protected names and current wildcard matches. In Bash each path component must start with a literal dot to match a hidden name. With only a hidden `.env`, `cat *` passes and `cat .e*` is refused. The hook includes hidden matches throughout the command when it detects `dotglob`, `GLOBIGNORE`, `BASHOPTS` or equivalent zsh options, or a `shopt`, `setopt` or `-O` option that is only known after expansion. Both rules look at the text of the whole command. They leave out the arguments of `echo`, `printf`, `grep`, `egrep`, `fgrep`, `rg` and `git commit`, `log` and `grep`, but only if every other command in the call is one of `cd`, `ls`, `cat`, `touch`, `mkdir`, `pwd`, `true`, `head`, `tail`, `wc`, `diff`, `stat`, `git status` or `git add`, without redirects, `$_` or substitutions other than `$(git rev-parse --show-toplevel)`. Read and Grep still include hidden matches. Removing or moving a write root’s contents with `rm -rf *` or `mv ./* /tmp/x` is refused even when the folder is empty. Large patterns can exceed the inspection budget and be refused.

**Slow inspections are refused.** Claude Code runs a command when its hook does not answer in time (10 seconds here). While the guard is on, it therefore gives up after 7 seconds and blocks the call with `inspection timed out`. Simplify or split the command.

**The folder of the call matters.** The guard is looked up from the folder of the call, then from the Claude project folder, and for file tools also from the folder of the target file. A call for which none of these leads to a repository with an active guard is not checked. Relative paths are resolved from the folder of the call.

If the guard's state file is damaged, unreadable or a symlink, the strictest rules apply.

### What the guard cannot catch

The guard recognises the common forms of known commands. A form it does not know can pass, so it catches mistakes but does not confine an agent.

- A shell profile or a sourced file can turn on `dotglob` without the hook seeing it. Then `*` can include hidden files.
- GNU `find` can reorder tests inside a group. An unconditional `-prune` next to other `-o` alternatives in the same group, such as `\( -prune -o -name x \) -type f`, may then not prune. Put `-path ./.git -prune -o` in front of the action instead.
- Commands inside scripts or interpreters, such as `python3 script.py` or `make`.
- The guard tracks folder changes and assignments in literal `eval` text. For unresolved arguments such as `eval "$CMD"` or `eval "$(ssh-agent -s)"`, it checks visible commands and keeps the current folder. It also keeps that folder after `source` and `.` without reading the sourced script. If any of these change folders, a later relative write can pass in the wrong folder.
- Writes by a command it does not know. Only redirects and a list of write commands are checked: `patch`, `mkdir`, `git apply`, `gzip`, `gunzip`, `touch`, `tee`, `cp`, `mv`, `ln`, `install`, `rm`, `unlink`, `truncate`, `dd`, `chmod`, `chown`, `sed -i`, `perl -i`, `sort -o`, `mktemp`, `find -delete`, `find -fprint`, `rsync`, `scp`, `curl` and `wget` (with their log, header and cookie files), `tar`, `unzip`, `git rm -r` and `--output` of `git diff`, `log` and `show`. A code formatter can still write anywhere you can.
- Paths inside patch files are invisible to the guard. It checks the working folder and explicit destinations for `patch` and `git apply`. Check-only and report-only modes skip write checks unless `git apply --apply` requests writes. Compression commands skip operand write checks when streaming to stdout, testing or listing files.
- A folder-wide Grep or recursive search can show a secret file’s contents. The hook checks explicit paths and patterns without walking the whole tree. It allows metadata queries and search terms such as `grep -rn .env docs/`.
- A read through an unresolved variable can reach a secret when the argument itself gives no clue to its name. The hook cannot predict every expansion, tool default, alias or change to a symlink between inspection and use.
- Unusual shell syntax that it does not recognise.
- Anything done while it is off or expired.

The hook protects `.3brains/scopes.json` and other control files from direct writes. A script, interpreter or MCP tool can still modify files outside the commands that the hook sees.

### `git ls-files` and `xargs`

`rm`, `touch`, `chmod` and `sed -i` are accepted behind `xargs` when the whole call is this one pipe:

```sh
git ls-files -z -- 'src/*.py' | xargs -0 sed -i 's/old/new/'
```

The guard runs the same `git ls-files` and checks every listed file like a path you typed. One secret, protected file or link out of the allowed folders refuses the whole command. Allowed options are `-z` and `--cached` for `git ls-files`, and `-0`, `-r` and `-n N` for `xargs`. Use `-z` and `-0` together; without them, names with spaces or special characters are refused. `sed -i` accepts a single `s` command without the flags `e` and `w`. With more than 500 files, or with anything before or after the pipe, these four commands are refused. For other writes use `find ... -exec`. Programs that the guard does not know as writing commands pass behind `xargs`, and so does `sed` without `-i`, whose script can still write with its `w` command.

## The scope check

Every agent run checks the working tree, including previously dirty files, staged changes, the commit and the symbolic branch. Any detected change during an agy run or a Codex review or plan returns 13. A writing run may change files in scope. These changes always violate the scope, whatever `--files` says:

- moving HEAD (`HEAD_MOVED`), or creating, moving or deleting a branch, a tag or the stash (`REFS_MOVED`);
- Git's config, hooks, `info/exclude` and `info/attributes`;
- hooks from `core.hooksPath` that are outside the repository or ignored by git. Other hook files in the repository follow the scope like any file;
- ignored credentials.

The report lists paths and ref names, never contents. Another process, or a commit of your own during the run, can cause a violation. A `git fetch` during the run does not: tags it brought are listed as `NEW_TAGS`, without a violation. A tag counts as fetched if a fetch ran in the meantime and it was listed there or points to a commit on a remote branch. A tag made by hand on such a commit, during a run with a fetch, looks the same, and so does one fetched from a copy of the repository. Check `NEW_TAGS`; `split` reports it as `new_tags`. Inspect the diff before retrying.

Ignored names include `.env` and its variants except example, sample, template and dist, extensionless credentials and credentials data files, key files and protected rc files. Ignored key and certificate files (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`) inside `node_modules`, `.venv`, `venv`, `site-packages`, `vendor` or `target` do not count, because installed packages contain them. The same names count in submodules and untracked nested repositories, up to four levels deep, but not in a repository inside an ignored folder: its files only appear in the list below. Other ignored files never fail the check: changed ones are listed as `IGNORED_CHANGED`, by name only. That list leaves out dependency and cache folders and `.3brains/`, shows at most 50 names and looks at no more than 2000 files or 1.5 seconds. A `NOTE` says when it was cut short or failed.

A dirty submodule or an untracked nested repository is reported as one path when its commit or its changed files differ. Large ones are compared in part by file size and time, so a change that keeps both is missed there. Comparing two snapshots cannot solve three things: edits undone before the check, writes that happen after it, and deliberate tampering with the checker. It also cannot tell who made a change. They never roll back edits.

## Safe to repeat

| Command | When you run it again |
|---|---|
| `setup-agy`, `agy-permissions apply` | Adds missing rules only. An unchanged file is not touched. Every change creates a new backup. |
| `guard on` / `guard off` | Renews the guard / does nothing if it is already off. |
| `split create` | Reuses clean worktrees at the current commit. Stops if one is modified, outdated or was not created by the plugin, or if the main checkout changed since the split began. |
| `split collect` | Writes the same patch if nothing changed. |
| `split apply` | Skips patches that are already applied. Stops if the main checkout changed since the last apply. |
| `split clean` | Does nothing if everything is already removed. |

`b3 run` is different: it calls the agent again and can change files. After a failed run, look at the changes before repeating it.

`split clean` removes only worktrees that the plugin created. It refuses when one contains edits that were not collected, or ignored files. `--force` discards both.

## Files and permissions

**Task history.** The main checkout’s `.3brains/runs/runs.jsonl` holds IDs, timestamps, classifications, agent settings, counts, timings, gate names and outcomes. Automatic measurements omit briefs, replies, paths, commands and gate details. Legacy `runlog add --kv` accepts arbitrary redacted fields, so keep sensitive text out of it. The log is never pruned. To erase all history and invalidate task IDs, run `rm .3brains/runs/runs.jsonl` from the main checkout between runs.

**Run retention defaults to 30 days.** Each run deletes older transcripts (named like `20260101T123456-a1b2c3.out` in `.3brains/runs/`) and older patches in `.3brains/patches/` whose worktree is no longer tracked. `B3_KEEP_RUNS_DAYS` changes the number of days; `0` or a negative value keeps both, and an invalid value means 30. A temporary `.brief` copy left by a killed run is deleted after one day, whatever the setting. The run log and your own briefs stay until you remove them.

Recognised output patterns become `[REDACTED:rule-id]` before storage and display. Patterns miss unfamiliar or transformed secrets. Providers receive briefs and files agents read. Session denies and text hooks cannot confine arbitrary scripts, interpreters or MCP tools.


- `.3brains/` is private to your user (mode 0700, files 0600). Files are replaced in one step, and a lock prevents parallel runs from losing updates.
- `b3` refuses symlinks for its state files, so they cannot redirect a write elsewhere.
- If your agy settings file is a symlink, `b3` updates the real file and keeps the link and its permissions. It does not modify a file with invalid JSON.
- `split` does not support submodules or repositories with a separate git directory.

## What to check yourself

- **Read the diff** before you commit. Tests and an AI review can both miss problems.
- **Check `.3brains.json` (symlinked configs are refused)** before you run gates on code you do not trust. Its `test_cmd` runs in a shell, like an `npm test` script.
- **Treat agent output as untrusted.** A file that an agent reads can contain instructions aimed at that agent.

Security reports: [SECURITY.md](../../../SECURITY.md).
