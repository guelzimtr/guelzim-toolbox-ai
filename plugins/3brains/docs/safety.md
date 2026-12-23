# Safety

[Back to the 3brains guide](../README.md)

3brains reduces the risk of agents damaging a repository or publishing something by mistake. It is not a sandbox, and it does not protect you from a malicious agent or repository.

| Protection | Prevents or detects | When it applies |
|---|---|---|
| Guard hook | Prevents commits, pushes, deploys and writes to protected files | Tool calls by Claude and its agents while the guard is on |
| Scope check | Detects edits outside the agreed files, and commits | After Codex runs that write code |
| Codex sandbox | Limits what Codex can write | Every Codex run; enforced by the Codex CLI |
| agy permissions | Limit the commands agy can run | Every agy run; enforced by the agy CLI |
| Credential scan | Refuses briefs that look like they contain secrets | Before every Codex or agy call |

The guard does not see commands that Codex and agy run inside their own processes.

## The guard

Claude turns the guard on before code is written and off at the end of the run. If a run stops unexpectedly, the guard expires after 4 hours. To turn it off yourself, see [Troubleshooting](troubleshooting.md#the-guard-blocks-a-command-you-want-to-run).

While it is on, it blocks:

- **git history:** `commit`, `cherry-pick`, `am`, `merge`, `rebase` and `revert`, unless you authorised commits;
- **publishing:** `git push`, creating or deleting tags, `gh` commands that create or merge pull requests, create releases, create or delete repositories or start workflows, and deploy or publish commands such as `kubectl apply`, `terraform apply`, `docker push`, `npm publish` and `twine upload`. Authorising commits does not allow these;
- **discarding work:** `git reset --hard`, `git clean -f`, `git restore`, `git stash`, forced checkouts and similar;
- **remote code:** `curl` or `wget` piped into a shell;
- **protected files:** `.env`, private keys and credential files, anything in `.git`, `.ssh`, `.aws` or `.gnupg`, and the plugin's own state files;
- **other locations:** writes outside the repository and its split worktrees. Bash may also write to the system temporary directory.

If the guard's state file is damaged, unreadable or a symlink, the strictest rules apply.

### What the guard cannot catch

- Commands inside scripts or interpreters, such as `python3 script.py` or `make`.
- Write targets that contain a variable, such as `echo x > "$FILE"`.
- Unusual shell syntax that it does not recognise.
- Anything done while it is off or expired.

## The scope check

For Codex runs that write code, `b3` compares the content of modified files before and after, so it also notices edits to files you had already changed. It reports problems and never undoes them.

It does not cover files ignored by git, agy runs, or changes made by other programs during the run.

## Safe to repeat

| Command | When you run it again |
|---|---|
| `setup-agy`, `agy-permissions apply` | Adds missing rules only. An unchanged file is not touched. Every change creates a new backup. |
| `guard on` / `guard off` | Renews the guard / does nothing if it is already off. |
| `split create` | Reuses clean worktrees at the current commit. Stops if one is modified, outdated or was not created by the plugin. |
| `split collect` | Writes the same patch if nothing changed. |
| `split apply` | Skips patches that are already applied. |
| `split clean` | Does nothing if everything is already removed. |

`b3 run` is different: it calls the agent again and can change files. After a failed run, look at the changes before repeating it.

`split clean` removes only worktrees that the plugin created. It refuses when one contains edits that were not collected, or ignored files. `--force` discards both.

## Files and permissions

- `.3brains/` is private to your user (mode 0700, files 0600). Files are replaced in one step, and a lock prevents parallel runs from losing updates.
- `b3` refuses symlinks for its state files, so they cannot redirect a write elsewhere.
- If your agy settings file is a symlink, `b3` updates the real file and keeps the link and its permissions. It does not modify a file with invalid JSON.
- `split` does not support submodules or repositories with a separate git directory.

## What to check yourself

- **Read the diff** before you commit. Tests and an AI review can both miss problems.
- **Check `.3brains.json`** before you run gates on code you do not trust. Its `test_cmd` runs in a shell, like an `npm test` script.
- **Treat agent output as untrusted.** A file that an agent reads can contain instructions aimed at that agent.

Security reports: [SECURITY.md](../../../SECURITY.md).
