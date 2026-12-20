---
name: 3brains-setup
description: One-step setup for agy read-only command access. Adds safe allow rules to the agy settings and verifies them with a headless probe.
argument-hint: "[--with-readers]"
disable-model-invocation: true
---

Set up agy so it can run read-only commands in headless mode.

1. Resolve the plugin root as two levels above this skill's base directory. From the user's repository run:

   `python3 "<plugin root>/scripts/b3.py" setup-agy $ARGUMENTS`

2. Report the result in plain words:
   - `ok`: say which rules were added (or that nothing changed) and that the probe passed. The backup is next to `settings.json` as `settings.json.bak.<timestamp>`.
   - `PROBE_FAILED`: show the `hint`. Do not add `--with-readers` yourself; it lets agy read any file, secrets included, so ask the user first.
   - `ERROR`: show the message. An invalid settings file is never modified.
3. The probe makes one small real agy call. Do not modify anything else.
