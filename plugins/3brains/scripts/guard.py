#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""PreToolUse guard for the 3brains plugin.

Inactive unless `.3brains/guard.json` exists in the main working tree and has not
expired (enabled by `b3.py guard on`). When active it blocks:
  - git commit/push/tag/cherry-pick/am, `reset --hard`, `clean -f` (unless allow_commit)
  - deploy and publish commands, remote-code pipes, GitHub release/PR mutations
  - writes to secret paths and anywhere outside the configured write roots
Blocking is signalled with exit code 2 and a message on stderr.
"""
import datetime as dt
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DENY_CMD = [
    (re.compile(r"\bgit\b[^;&|\n]*?\s(commit|push|tag|cherry-pick|am)\b"), "git commit/push/tag", True),
    (re.compile(r"\bgit\b[^;&|\n]*?\sreset\s+--hard\b"), "git reset --hard", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\sclean\s+-\w*f"), "git clean -f", False),
    (re.compile(r"\bgh\s+(pr\s+(create|merge)|release\s+create|repo\s+(create|delete)|workflow\s+run)\b"), "GitHub mutation", False),
    (re.compile(r"\b(kubectl\s+(apply|delete|replace|rollout)|helm\s+(install|upgrade|uninstall)|terraform\s+(apply|destroy)|"
                r"docker\s+push|npm\s+publish|twine\s+upload|cargo\s+publish|ansible-playbook|systemctl\s+(restart|stop|disable))\b"),
     "deploy/publish command", False),
    (re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(ba|z)?sh\b"), "remote code piped to shell", False),
]
SECRET_BASENAMES = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "credentials*", "*.p12", "*.pfx", ".npmrc", ".pypirc"]
SECRET_DIRS = {".git", ".ssh", ".aws", ".gnupg"}


def find_cfg(cwd):
    p = Path(cwd).resolve()
    for d in [p] + list(p.parents):
        f = d / ".3brains" / "guard.json"
        if f.is_file():
            return f
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if out:
            f = Path(out).parent / ".3brains" / "guard.json"
            if f.is_file():
                return f
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def block(msg):
    sys.stderr.write(f"3brains guard: {msg}\n")
    sys.exit(2)


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    f = find_cfg(cwd)
    if not f:
        return 0
    try:
        cfg = json.loads(f.read_text())
        exp = dt.datetime.fromisoformat(cfg["expires"].replace("Z", "+00:00"))
        if exp < dt.datetime.now(dt.timezone.utc):
            return 0
    except (OSError, ValueError, KeyError):
        return 0
    tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
    if tool == "Bash":
        cmd = ti.get("command", "")
        for rx, label, commit_rule in DENY_CMD:
            if rx.search(cmd):
                if commit_rule and cfg.get("allow_commit"):
                    continue
                block(f"blocked {label}. Ask the user for explicit authorization.")
        return 0
    if tool in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
        raw = ti.get("file_path") or ti.get("notebook_path") or ""
        if not raw:
            return 0
        path = Path(raw)
        if not path.is_absolute():
            path = Path(cwd) / path
        path = Path(os.path.realpath(path))
        if any(part in SECRET_DIRS for part in path.parts) or any(fnmatch.fnmatch(path.name, g) for g in SECRET_BASENAMES):
            block(f"blocked write to protected path {path}")
        roots = [Path(os.path.realpath(r)) for r in cfg.get("write_roots", [])]
        if roots and not any(path == r or r in path.parents for r in roots):
            block(f"blocked write outside allowed roots: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
