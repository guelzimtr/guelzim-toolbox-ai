#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""Release consistency checks for the 3brains plugin. Exit 1 and list problems on failure."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import b3  # noqa: E402

TOKENS = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "BLOCKING", "FOLLOW_UP", "APPROVED", "APPROVED_WITH_COMMENTS", "CHANGES_REQUIRED"]
STALE = ["agy-architect", "codex-developer"]
APACHE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def frontmatter(path):
    m = re.match(r"---\n(.*?)\n---\n", path.read_text(), re.S)
    return dict(l.split(":", 1) for l in m.group(1).splitlines() if ":" in l) if m else None


def check():
    errs = []
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    ver = plugin["version"]
    if ver != b3.VERSION:
        errs.append(f"plugin.json {ver} != b3.VERSION {b3.VERSION}")
    mp = next((c for c in (ROOT / ".claude-plugin" / "marketplace.json",
                           ROOT.parent.parent / ".claude-plugin" / "marketplace.json") if c.exists()), None)
    if mp:
        entries = [p for p in json.loads(mp.read_text())["plugins"] if p["name"] == plugin["name"]]
        if not entries or entries[0].get("version") != ver:
            errs.append(f"marketplace.json version mismatch (plugin {ver})")
    m_r = re.search(r"^# .*\(v(\d+\.\d+\.\d+)\)", (ROOT / "README.md").read_text(), re.M)
    if not m_r or m_r.group(1) != ver:
        errs.append(f"README title version {m_r.group(1) if m_r else None} != {ver}")
    import hashlib
    lic = ROOT / "LICENSE"
    if not lic.exists() or hashlib.sha256(lic.read_bytes()).hexdigest() != APACHE_SHA256:
        errs.append("LICENSE missing or not the canonical Apache-2.0 text")
    if not (ROOT / "NOTICE").exists():
        errs.append("NOTICE missing")
    if plugin.get("license") != "Apache-2.0":
        errs.append(f"plugin.json license {plugin.get('license')!r} != 'Apache-2.0'")
    cl = (ROOT / "CHANGELOG.md").read_text()
    m = re.search(r"^## \[?(\d+\.\d+\.\d+)", cl, re.M)
    if not m or m.group(1) != ver:
        errs.append(f"CHANGELOG top entry {m.group(1) if m else None} != {ver}")
    json.loads((ROOT / "hooks" / "hooks.json").read_text())
    for d in sorted((ROOT / "skills").iterdir()):
        sk = d / "SKILL.md"
        if not sk.exists():
            errs.append(f"{d.name}: missing SKILL.md"); continue
        fm = frontmatter(sk)
        if not fm or fm.get("name", "").strip() != d.name:
            errs.append(f"{d.name}: frontmatter name mismatch")
    for ag in sorted((ROOT / "agents").glob("*.md")):
        fm = frontmatter(ag)
        if not fm or fm.get("name", "").strip() != ag.stem:
            errs.append(f"agent {ag.stem}: frontmatter name mismatch")
    for f in list((ROOT / "skills").rglob("*.md")) + list((ROOT / "agents").glob("*.md")):
        txt = f.read_text()
        for s in STALE:
            if s in txt:
                errs.append(f"{f.relative_to(ROOT)} references removed agent {s}")
    rubric = (ROOT / "skills/3brains/references/review-rubric.md").read_text()
    reviewer = (ROOT / "agents/security-reviewer.md").read_text()
    for t in TOKENS:
        if t not in rubric or t not in reviewer:
            errs.append(f"review token {t} missing from rubric or reviewer")
    return errs


if __name__ == "__main__":
    problems = check()
    for p in problems:
        print("FAIL:", p)
    print("release check:", "FAILED" if problems else "ok")
    sys.exit(1 if problems else 0)
