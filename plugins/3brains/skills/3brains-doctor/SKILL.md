---
name: 3brains-doctor
description: Preflight check for the 3brains plugin. Verifies CLIs, git worktrees, agy model flags, failure-classification patterns, hooks and plugin integrity.
disable-model-invocation: true
---

Run the plugin preflight and report the result.

The probe makes one small real agy call; mention that it uses a little agy quota.

1. Resolve the plugin root as two levels above this skill's base directory. Run, from the user's repository:

   `python3 "<plugin root>/scripts/b3.py" doctor --probe`

2. Show the table. For each WARN or FAIL, give the one-line consequence and the fix:
   - `codex` or `agy` missing: that role relies on failover; install and authenticate it.
   - `agy model/effort flags` WARN: effort only changes timeout and requested depth; if agy has a model flag, set `B3_AGY_EXTRA_ARGS`.
   - `agy permissions` WARN: agy may prompt in headless mode; offer to run `python3 "<plugin root>/scripts/b3.py" agy-permissions apply` (add `--with-deny` if the user wants explicit deny rules). Only run it if the user agrees, since it edits their agy settings.
   - `agy headless probe` FAIL: agy cannot run commands in headless mode, so every plan run would fail silently; run `agy-permissions apply` (with the user's agreement) and re-probe. If it still fails, ask the user to run `agy` interactively once to see which command prompts, then add that exact `command(...)` rule.
   - `plugin version` WARN: the installed copy is stale; update the plugin and start a new session.
   - Any `classify:` FAIL: stop; the failure patterns are broken.
3. Also run `python3 "<plugin root>/scripts/b3.py" limits status` and `guard status`, and report any active limits or an active guard (a guard left on blocks commits and pushes; offer `guard off`).
4. Do not modify anything.
