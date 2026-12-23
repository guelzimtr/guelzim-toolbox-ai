---
name: 3brains-setup
description: One-step setup for agy read-only command access. Adds safe allow rules to the agy settings and verifies them with a headless probe.
argument-hint: "[--with-readers]"
disable-model-invocation: true
---

Set up agy so it can run read-only commands in headless mode.

Tell the user in one line that Claude is updating agy's read-only settings and agy is testing headless access.

1. Resolve the plugin root as two levels above this skill's base directory. From the user's repository run:

   `python3 "<plugin root>/scripts/b3.py" setup-agy $ARGUMENTS`

2. Report the result in plain words:
   - `ok`: say which rules were added (or that nothing changed) and whether the probe passed (`verified: true` or cached). If `verified: false`, report the inconclusive result and that the next setup will probe again. A unique backup is next to the real settings file as `<filename>.bak.<unique suffix>` when an existing file changed.
   - `PROBE_FAILED`: show the `hint`. Do not add `--with-readers` yourself; it lets agy read any file, secrets included, so ask the user first.
   - `ERROR`: show the message. An invalid settings file is never modified.
3. The probe makes a small real agy call and retries once if inconclusive. Do not modify anything else.
