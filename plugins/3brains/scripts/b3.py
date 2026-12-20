#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""b3: deterministic helpers for the 3brains plugin.

Subcommands: classify, limits, run, split, gates, runlog, guard, agy-permissions, setup-agy, doctor.
Standard library only. No network access. Never commits, pushes or deploys.
"""
import argparse
import datetime as dt
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

UTC = dt.timezone.utc
VERSION = "0.2.10"

EXIT_OK, EXIT_REFUSED, EXIT_LIMIT, EXIT_TRANSIENT, EXIT_ERROR, EXIT_SCOPE, EXIT_CONFLICT, EXIT_PERMISSION = 0, 3, 10, 11, 12, 13, 14, 15


# ---------------------------------------------------------------- utilities
def now():
    return dt.datetime.now(UTC)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    s = s.strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.astimezone(UTC)


def sh(cmd, cwd=None, timeout=120, check=False, input_text=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=input_text)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {p.stderr.strip() or p.stdout.strip()}")
    return p


def repo_root(cwd=None):
    cwd = cwd or os.getcwd()
    try:
        p = sh(["git", "rev-parse", "--show-toplevel"], cwd=cwd, timeout=20)
        if p.returncode == 0 and p.stdout.strip():
            return Path(p.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path(cwd)


def main_root(cwd=None):
    """Root of the main working tree even when called from a linked worktree."""
    cwd = cwd or os.getcwd()
    try:
        p = sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd, timeout=20)
        if p.returncode == 0 and p.stdout.strip():
            common = Path(p.stdout.strip())
            if common.name == ".git":
                return common.parent
    except (OSError, subprocess.TimeoutExpired):
        pass
    return repo_root(cwd)


def state_dir(cwd=None):
    d = main_root(cwd) / ".3brains"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    # keep runtime state out of git without touching tracked files
    try:
        p = sh(["git", "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], cwd=str(main_root(cwd)), timeout=20)
        if p.returncode == 0:
            ex = Path(p.stdout.strip())
            ex.parent.mkdir(parents=True, exist_ok=True)
            txt = ex.read_text() if ex.exists() else ""
            if ".3brains/" not in txt:
                with open(ex, "a") as f:
                    f.write(("" if txt.endswith("\n") or not txt else "\n") + ".3brains/\n")
    except (OSError, subprocess.TimeoutExpired):
        pass
    return d


def write_json_atomic(path, obj):
    tmp = Path(str(path) + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


# ------------------------------------------------------------ secret scan
LEAK_RULES = [
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("api-key-sk", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    ("assigned-secret", re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]")),
]


def detect_leaks(text):
    # Returns only fixed rule ids, never matched text, so results are safe to print.
    hits = []
    for name, rx in LEAK_RULES:
        if rx.search(text):
            hits.append(name)
    return hits


# ------------------------------------------------------------ classification
STRONG_RE = re.compile(
    r"(usage|quota|daily|weekly|monthly|credits?|message|token)s?[ _-]*limit"
    r"|limit[ _-]*(reached|exceeded|hit)"
    r"|(quota|credits?)[ _-]*(exceeded|exhausted|depleted)"
    r"|out of (usage|credits)"
    r"|hit your .{0,30}limit"
    r"|exceeded your (current )?quota"
    r"|insufficient[_ ]quota",
    re.I,
)
RATE_RE = re.compile(r"rate[ _-]?limit", re.I)
SERVER_RE = re.compile(
    r"\b(?:http|status|status code|error code|code)\b[ :=/]*[\w.]{0,6}[ :=]*\b(?:429|50[0234])\b"
    r"|\b(?:429|50[0234])\s+(?:too many|service|bad gateway|gateway|internal)"
    r"|too many requests|overloaded|temporarily unavailable|ECONNRESET|ETIMEDOUT|connection reset",
    re.I,
)
UNIT = {"d": 86400, "day": 86400, "days": 86400, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
        "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}
REL_RE = re.compile(
    r"(?:reset|resets|try again|retry|available again|wait)[^\n]{0,30}?((?:\d+\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,]*(?:and\s*)?)+)",
    re.I,
)
ISO_RE = re.compile(
    r"(?:reset|resets|try again|available)[^\n]{0,40}?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)",
    re.I,
)
RETRY_AFTER_RE = re.compile(r"retry[- ]after[:= ]+(\d+)", re.I)
PREAMBLE_RE = re.compile(r"(?i)^(i'll|i will|i'm going to|i am going to|i need to|let me|first,? (?:i'll|i will|let me)|before )")
STRUCT_RE = re.compile(r"(?m)^\s*(#{1,6} |[-*] |\d+[.)] |```)")


def is_preamble_only(text):
    """True when an agent replied with only a short announcement ("I'll check ... before drafting the plan")."""
    t = (text or "").strip()
    return bool(t) and len(t) < 400 and len(t.splitlines()) <= 3 and bool(PREAMBLE_RE.match(t)) and not STRUCT_RE.search(t)


PERM_RE = re.compile(r"cannot prompt|auto-?denied|permission[^\n]{0,30}denied|dangerously-skip-permissions|required (?:a|the) \"?\w+\"? permission", re.I)


def parse_reset_seconds(text):
    m = ISO_RE.search(text)
    if m:
        try:
            return max(0.0, (parse_iso(m.group(1)) - now()).total_seconds())
        except ValueError:
            pass
    m = REL_RE.search(text)
    if m:
        total = sum(int(n) * UNIT[u.lower()] for n, u in re.findall(r"(\d+)\s*([A-Za-z]+)", m.group(1)) if u.lower() in UNIT)
        if total:
            return float(total)
    m = RETRY_AFTER_RE.search(text)
    if m:
        return float(m.group(1))
    return None


def classify(text, code=1, timed_out=False):
    """Return dict(kind=OK|LIMIT|TRANSIENT|ERROR, scope, reset_seconds, rate_limited, raw)."""
    if code == 0 and not timed_out:
        return {"kind": "OK", "scope": "unknown", "reset_seconds": None, "rate_limited": False, "raw": ""}
    tail = text[-6000:]
    secs = parse_reset_seconds(tail)
    low = tail.lower()
    scope = "unknown"
    if "week" in low:
        scope = "weekly"
    elif re.search(r"\bdaily\b|\bday\b|24[ -]?hours?|\b5[ -]?hours?\b", low):
        scope = "daily"
    elif secs is not None:
        scope = "weekly" if secs >= 3 * 86400 else "daily"
    raw = ""
    for line in tail.splitlines():
        if STRONG_RE.search(line) or RATE_RE.search(line) or SERVER_RE.search(line):
            raw = line.strip()[:300]
            break
    strong, rate, server = STRONG_RE.search(tail), RATE_RE.search(tail), SERVER_RE.search(tail)
    if strong:
        if secs is not None and secs < 300:
            kind = "TRANSIENT"
        else:
            kind = "LIMIT"
    elif rate or server:
        kind = "LIMIT" if (secs is not None and secs >= 300) else "TRANSIENT"
    else:
        kind = "ERROR"
    return {"kind": kind, "scope": scope, "reset_seconds": secs, "rate_limited": bool(rate or strong), "raw": raw}


# ------------------------------------------------------------------- limits
def limits_path(cwd=None):
    return state_dir(cwd) / "limits.json"


def limits_load(cwd=None):
    data = read_json(limits_path(cwd), {})
    return data if isinstance(data, dict) else {}


def limits_record(agent, secs, scope, raw, cwd=None):
    if secs is None:
        secs = 24 * 3600 if scope == "weekly" else 3600
    data = limits_load(cwd)
    data[agent] = {"until": iso(now() + dt.timedelta(seconds=secs)), "scope": scope, "raw": raw, "recorded": iso(now())}
    write_json_atomic(limits_path(cwd), data)
    return data[agent]


def limits_clear(agent, cwd=None):
    data = limits_load(cwd)
    if agent in data:
        del data[agent]
        write_json_atomic(limits_path(cwd), data)
        return True
    return False


def limits_state(agent, cwd=None):
    e = limits_load(cwd).get(agent)
    if not e:
        return {"agent": agent, "state": "available"}
    try:
        until = parse_iso(e["until"])
    except (KeyError, ValueError):
        return {"agent": agent, "state": "available"}
    st = "limited" if until > now() else "probe_due"
    return {"agent": agent, "state": st, "until": e["until"], "scope": e.get("scope", "unknown"), "raw": e.get("raw", "")}


# ------------------------------------------------------------------- runlog
def runlog_add(entry, cwd=None):
    d = state_dir(cwd) / "runs"
    d.mkdir(parents=True, exist_ok=True)
    entry = dict(entry)
    entry.setdefault("ts", iso(now()))
    with open(d / "runs.jsonl", "a") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def runlog_summary(cwd=None):
    p = state_dir(cwd) / "runs" / "runs.jsonl"
    rows = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    by = {}
    for r in rows:
        k = (r.get("agent", "?"), r.get("status", "?"))
        by[k] = by.get(k, 0) + 1
    return {"total": len(rows), "by_agent_status": {f"{a}:{s}": n for (a, s), n in sorted(by.items())},
            "failovers": sum(1 for r in rows if r.get("event") == "failover")}


# ---------------------------------------------------------------- git status
def porcelain(cwd):
    p = sh(["git", "status", "--porcelain", "--untracked-files=all"], cwd=cwd, timeout=60)
    out = {}
    for line in p.stdout.splitlines():
        if len(line) > 3:
            out[line[3:].strip().strip('"')] = line[:2]
    return out


def in_scope(path, patterns):
    if not patterns:
        return True
    for pat in patterns:
        pat = pat.strip()
        if not pat:
            continue
        if pat.endswith("/"):
            if path.startswith(pat):
                return True
        elif fnmatch.fnmatch(path, pat) or path == pat or path.startswith(pat.rstrip("/") + "/"):
            return True
    return False


# ---------------------------------------------------------------------- run
CODEX_TIMEOUT = {"low": 600, "medium": 1200, "high": 2400}
AGY_TIMEOUT = {"low": 180, "medium": 420, "high": 900}


def emit(fields, body=None):
    for k, v in fields:
        print(f"{k}: {v}")
    if body is not None:
        print("---")
        print(body)


def build_cmd(agent, mode, effort, brief_text):
    if agent == "codex":
        sandbox = "read-only" if mode == "review" else "workspace-write"
        cmd = ["codex", "exec", "--sandbox", sandbox]
        if os.environ.get("CODEX_MODEL"):
            cmd += ["-m", os.environ["CODEX_MODEL"]]
        cmd += ["-c", f'model_reasoning_effort="{effort}"', "-"]
        return cmd, brief_text
    cmd = ["agy", "--mode", "plan", "-p", brief_text]
    extra = os.environ.get("B3_AGY_EXTRA_ARGS")
    if extra:
        cmd += shlex.split(extra)
    return cmd, None


def cmd_run(a):
    agent, mode, effort = a.agent, a.mode, a.effort
    workdir = str(Path(a.workdir or os.getcwd()).resolve())
    brief_text = Path(a.brief).read_text()
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    hits = detect_leaks(brief_text)
    if hits:
        emit([("STATUS", "REFUSED"), ("AGENT", agent), ("REASON", "brief appears to contain credentials: " + ",".join(hits))])
        return EXIT_REFUSED
    st = limits_state(agent, workdir)
    if st["state"] == "limited":
        emit([("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", st["scope"]), ("RESET_AT", st["until"]),
              ("RAW", st.get("raw", "")), ("NOTE", "cached; agent not invoked")])
        return EXIT_LIMIT
    scale = float(os.environ.get("B3_TIMEOUT_SCALE", "1"))
    base = (CODEX_TIMEOUT if agent == "codex" else AGY_TIMEOUT)[effort]
    timeout = a.timeout or int(base * scale)
    writes = agent == "codex" and mode in ("implement", "remediate")
    before = porcelain(workdir) if writes else {}
    cmd, stdin = build_cmd(agent, mode, effort, brief_text)
    retry_delay = float(os.environ.get("B3_RETRY_DELAY", "30"))
    started = time.time()
    verdict, last = None, None
    for attempt in range(2):
        timed_out = False
        try:
            p = subprocess.run(cmd, input=stdin, cwd=workdir, capture_output=True, text=True, timeout=timeout)
            code, out, err = p.returncode, p.stdout, p.stderr
        except FileNotFoundError:
            emit([("STATUS", "ERROR"), ("AGENT", agent), ("EXIT", "127"), ("RAW", f"{cmd[0]} not found on PATH")])
            runlog_add({"agent": agent, "mode": mode, "effort": effort, "status": "ERROR", "id": run_id}, workdir)
            return EXIT_ERROR
        except subprocess.TimeoutExpired as e:
            timed_out, code = True, 124
            out = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = (e.stderr or b"").decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
        last = (code, out, err, timed_out)
        verdict = classify(err + "\n" + out, code, timed_out)
        if verdict["kind"] != "TRANSIENT" or attempt == 1:
            break
        time.sleep(retry_delay)
    code, out, err, timed_out = last
    dur = round(time.time() - started, 1)
    sd = state_dir(workdir)
    (sd / "runs").mkdir(exist_ok=True)
    outfile = sd / "runs" / f"{run_id}.out"
    outfile.write_text(out + ("\n[stderr]\n" + err if err else ""))
    os.chmod(outfile, 0o600)
    kind = verdict["kind"]
    if kind == "TRANSIENT" and verdict["rate_limited"]:
        kind = "LIMIT"  # repeated rate limiting is treated as a limit
    entry = {"id": run_id, "agent": agent, "mode": mode, "effort": effort, "duration_s": dur, "exit": code}
    perm_line = next((l.strip()[:300] for l in (err + "\n" + out).splitlines() if PERM_RE.search(l)), "")
    if perm_line and not out.strip():
        fix = (f'python3 "{Path(__file__).resolve()}" agy-permissions apply' if agent == "agy"
               else "grant the agent the permission it needs, then re-run once")
        emit([("STATUS", "PERMISSION_DENIED"), ("AGENT", agent), ("EXIT", code), ("RAW", perm_line), ("FIX", fix),
              ("NOTE", "do not retry with the same settings; failover does not apply (not a usage limit)")])
        runlog_add({**entry, "status": "PERMISSION_DENIED"}, workdir)
        return EXIT_PERMISSION
    if code == 0 and not timed_out and not out.strip() and (agent == "agy" or mode == "review"):
        emit([("STATUS", "EMPTY_OUTPUT"), ("AGENT", agent), ("EXIT", code),
              ("RAW", (err.strip().splitlines() or [""])[-1][:300]),
              ("NOTE", "agent exited 0 but produced no output; treated as a failure, not a result")])
        runlog_add({**entry, "status": "EMPTY_OUTPUT"}, workdir)
        return EXIT_ERROR
    if code == 0 and not timed_out and agent == "agy" and is_preamble_only(out):
        emit([("STATUS", "PREAMBLE_ONLY"), ("AGENT", agent), ("EXIT", code), ("RAW", out.strip()[:300]),
              ("NOTE", "agent printed only an announcement and no result; treated as a failure, not a plan. "
                       "Retry once; if it repeats, fail over to another planner")])
        runlog_add({**entry, "status": "PREAMBLE_ONLY"}, workdir)
        return EXIT_ERROR
    if kind == "LIMIT":
        rec = limits_record(agent, verdict["reset_seconds"], verdict["scope"], verdict["raw"], workdir)
        fields = [("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", rec["scope"]), ("RESET_AT", rec["until"]),
                  ("RAW", verdict["raw"])]
        if writes:
            fields.append(("PARTIAL_STATE", json.dumps(sorted(set(porcelain(workdir)) - set(before)))))
        emit(fields)
        runlog_add({**entry, "status": "LIMIT"}, workdir)
        return EXIT_LIMIT
    if kind in ("TRANSIENT", "ERROR"):
        tail = (err or out)[-1500:]
        emit([("STATUS", "TRANSIENT_FAILED" if kind == "TRANSIENT" else "ERROR"), ("AGENT", agent), ("EXIT", code),
              ("RAW", verdict["raw"] or tail.strip().splitlines()[-1] if tail.strip() else "")], tail)
        runlog_add({**entry, "status": kind}, workdir)
        return EXIT_TRANSIENT if kind == "TRANSIENT" else EXIT_ERROR
    limits_clear(agent, workdir)
    fields = [("STATUS", "OK"), ("AGENT", agent), ("MODE", mode), ("EFFORT", effort), ("DURATION_S", dur), ("OUTPUT_FILE", str(outfile))]
    exit_code = EXIT_OK
    if writes:
        after = porcelain(workdir)
        changed = sorted(p for p in after if p not in before or after[p] != before[p])
        scope = [s for s in (a.files or "").split(",") if s.strip()]
        violations = [p for p in changed if not in_scope(p, scope)] if scope else []
        fields += [("CHANGED_FILES", json.dumps(changed))]
        if violations:
            fields += [("SCOPE_VIOLATION", json.dumps(violations))]
            exit_code = EXIT_SCOPE
        entry["files_changed"] = len(changed)
    if writes:
        # implementation transcripts are long and rarely needed: keep only the tail in context
        cap = int(os.environ.get("B3_MAX_OUT_IMPLEMENT", "3000"))
        body = out if len(out) <= cap else f"[trimmed to the last {cap} characters; full output in {outfile}]\n" + out[-cap:]
    else:
        cap = int(os.environ.get("B3_MAX_OUT", "60000"))
        body = out if len(out) <= cap else out[:cap] + f"\n[truncated; full output in {outfile}]"
    emit(fields, body)
    runlog_add({**entry, "status": "OK" if exit_code == 0 else "SCOPE_VIOLATION"}, workdir)
    return exit_code


# --------------------------------------------------------------------- split
def wt_path(root, slice_name):
    return root.parent / f"{root.name}-wt-{slice_name}"


def cmd_split(a):
    root = main_root()
    if a.action == "create":
        dirty = sorted(porcelain(str(root)))
        res = {}
        for s in a.slices:
            if not re.fullmatch(r"[A-Za-z0-9._-]+", s):
                print(f"invalid slice name: {s}", file=sys.stderr)
                return EXIT_ERROR
            p = wt_path(root, s)
            if p.exists():
                print(f"worktree already exists: {p}", file=sys.stderr)
                return EXIT_ERROR
            sh(["git", "worktree", "add", "--detach", str(p), "HEAD"], cwd=str(root), check=True)
            res[s] = str(p)
        print(json.dumps({"worktrees": res, "main_dirty": dirty,
                          "warning": "worktrees start from HEAD; uncommitted changes in main are not included" if dirty else ""}, indent=2))
        return EXIT_OK
    if a.action == "collect":
        p = wt_path(root, a.slice)
        if not p.exists():
            print(f"no worktree for slice {a.slice}", file=sys.stderr)
            return EXIT_ERROR
        sh(["git", "add", "-A"], cwd=str(p), check=True)
        names = [n for n in sh(["git", "diff", "--cached", "--name-only", "HEAD"], cwd=str(p), check=True).stdout.splitlines() if n]
        patch = sh(["git", "diff", "--cached", "--binary", "HEAD"], cwd=str(p), check=True).stdout
        sd = state_dir() / "patches"
        sd.mkdir(exist_ok=True)
        pf = sd / f"{a.slice}.patch"
        pf.write_text(patch)
        scope = a.files or []
        violations = [n for n in names if scope and not in_scope(n, scope)]
        print(json.dumps({"slice": a.slice, "files": names, "violations": violations, "patch": str(pf)}, indent=2))
        return EXIT_SCOPE if violations else EXIT_OK
    if a.action == "apply":
        sets = {}
        for pf in a.patches:
            out = sh(["git", "apply", "--numstat", pf], cwd=str(root), check=True).stdout
            sets[pf] = {ln.split("\t")[-1] for ln in out.splitlines() if ln.strip()}
        seen, overlap = {}, []
        for pf, fs in sets.items():
            for f in fs:
                if f in seen:
                    overlap.append(f)
                seen[f] = pf
        if overlap:
            print(json.dumps({"status": "CONFLICT", "reason": "patches touch the same files", "files": sorted(set(overlap))}))
            return EXIT_CONFLICT
        for pf in a.patches:
            c = sh(["git", "apply", "--check", pf], cwd=str(root))
            if c.returncode != 0:
                print(json.dumps({"status": "CONFLICT", "patch": pf, "error": c.stderr.strip()}))
                return EXIT_CONFLICT
        for pf in a.patches:
            sh(["git", "apply", pf], cwd=str(root), check=True)
        print(json.dumps({"status": "APPLIED", "patches": a.patches}))
        return EXIT_OK
    if a.action == "clean":
        names = a.slices or [p.name.split("-wt-", 1)[1] for p in root.parent.glob(f"{root.name}-wt-*")]
        for s in names:
            p = wt_path(root, s)
            if p.exists():
                sh(["git", "worktree", "remove", "--force", str(p)], cwd=str(root))
        sh(["git", "worktree", "prune"], cwd=str(root))
        print(json.dumps({"status": "CLEANED", "slices": names}))
        return EXIT_OK
    return EXIT_ERROR


# --------------------------------------------------------------------- gates
def run_gate(name, cmd, cwd, timeout=900):
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
        tail = "\n".join((p.stdout + p.stderr).strip().splitlines()[-15:])
        return {"name": name, "status": "pass" if p.returncode == 0 else "fail", "detail": tail}
    except subprocess.TimeoutExpired:
        return {"name": name, "status": "fail", "detail": f"timed out after {timeout}s"}
    except OSError as e:
        return {"name": name, "status": "skipped", "detail": str(e)}


def added_lines(cwd):
    text = sh(["git", "diff", "HEAD", "-U0"], cwd=cwd, timeout=60).stdout
    added = [ln[1:] for ln in text.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    for rel in porcelain(cwd):
        fp = Path(cwd) / rel
        if fp.is_file() and fp.stat().st_size < 1_000_000:
            try:
                added += fp.read_text().splitlines()
            except (OSError, UnicodeDecodeError):
                pass
    return "\n".join(added)


def cmd_gates(a):
    cwd = str(Path(a.workdir or os.getcwd()).resolve())
    only = set(a.only.split(",")) if a.only else None
    results = []

    def want(n):
        return only is None or n in only

    if want("tests"):
        cmd = a.test_cmd
        if not cmd:
            p = Path(cwd)
            pj = read_json(p / "package.json", {})
            if (pj.get("scripts") or {}).get("test"):
                cmd = "npm test --silent"
            elif (p / "pytest.ini").exists() or (p / "tests").is_dir() or (p / "pyproject.toml").exists():
                cmd = f"{shlex.quote(sys.executable)} -m pytest -q" if shutil.which("pytest") or _has_module("pytest") else None
            elif (p / "go.mod").exists():
                cmd = "go test ./..."
            elif (p / "Cargo.toml").exists():
                cmd = "cargo test"
            elif (p / "Makefile").exists() and re.search(r"^test:", (p / "Makefile").read_text(), re.M):
                cmd = "make test"
        results.append(run_gate("tests", cmd, cwd) if cmd else {"name": "tests", "status": "skipped", "detail": "no test command detected"})
    if want("lint"):
        ran = False
        p = Path(cwd)
        if shutil.which("ruff") and (list(p.glob("*.py")) or (p / "pyproject.toml").exists()):
            results.append(run_gate("lint:ruff", ["ruff", "check", "."], cwd)); ran = True
        scripts = [str(f) for f in p.rglob("*.sh") if ".git" not in f.parts][:200]
        if shutil.which("shellcheck") and scripts:
            results.append(run_gate("lint:shellcheck", ["shellcheck"] + scripts, cwd)); ran = True
        if shutil.which("golangci-lint") and (p / "go.mod").exists():
            results.append(run_gate("lint:golangci", ["golangci-lint", "run"], cwd)); ran = True
        if (p / "node_modules/.bin/eslint").exists():
            results.append(run_gate("lint:eslint", [str(p / "node_modules/.bin/eslint"), "."], cwd)); ran = True
        if not ran:
            results.append({"name": "lint", "status": "skipped", "detail": "no linter available"})
    if want("secrets"):
        hits = detect_leaks(added_lines(cwd))
        results.append({"name": "secrets:builtin", "status": "fail" if hits else "pass", "detail": ",".join(hits)})
        if shutil.which("gitleaks"):
            results.append(run_gate("secrets:gitleaks", ["gitleaks", "detect", "--no-banner", "--redact", "--no-git"], cwd))
    if want("sast"):
        cfg = os.environ.get("B3_SEMGREP_CONFIG")
        if shutil.which("semgrep") and cfg:
            results.append(run_gate("sast:semgrep", ["semgrep", "--config", cfg, "--error", "--quiet", "--metrics=off"], cwd))
        else:
            results.append({"name": "sast", "status": "skipped",
                            "detail": "set B3_SEMGREP_CONFIG to a local ruleset (registry rules need network)"})
    if want("audit"):
        if os.environ.get("B3_ALLOW_NETWORK_AUDIT") == "1":
            p = Path(cwd)
            if shutil.which("pip-audit") and (p / "requirements.txt").exists():
                results.append(run_gate("audit:pip", ["pip-audit", "-r", "requirements.txt"], cwd))
            if shutil.which("npm") and (p / "package-lock.json").exists():
                results.append(run_gate("audit:npm", ["npm", "audit", "--audit-level=high"], cwd))
            if shutil.which("govulncheck") and (p / "go.mod").exists():
                results.append(run_gate("audit:go", ["govulncheck", "./..."], cwd))
        else:
            results.append({"name": "audit", "status": "skipped",
                            "detail": "dependency audits need network; set B3_ALLOW_NETWORK_AUDIT=1 to enable"})
    failed = [r["name"] for r in results if r["status"] == "fail"]
    print(json.dumps({"failed": failed, "results": results}, indent=2))
    return 1 if failed else 0


def _has_module(name):
    try:
        __import__(name)
        return True
    except ImportError:
        return False


# --------------------------------------------------------------------- guard
def cmd_guard(a):
    path = state_dir() / "guard.json"
    if a.action == "on":
        roots = [str(Path(r).resolve()) for r in (a.write_root or [])] or [str(main_root())]
        cfg = {"expires": iso(now() + dt.timedelta(minutes=a.ttl_min)), "allow_commit": bool(a.allow_commit), "write_roots": roots}
        write_json_atomic(path, cfg)
        print(json.dumps(cfg))
    elif a.action == "off":
        if path.exists():
            path.unlink()
        print(json.dumps({"guard": "off"}))
    else:
        print(json.dumps(read_json(path, {"guard": "off"})))
    return 0



# ------------------------------------------------------------ agy permissions
AGY_ALLOW = [
    "command(git status)", "command(git diff)", "command(git log)", "command(git show)",
    "command(git ls-files)", "command(git blame)", "command(git rev-parse)",
    "command(git describe)", "command(git shortlog)", "command(git worktree list)",
    "command(ls)", "command(pwd)", "command(tree)", "command(wc)",
    "command(stat)", "command(file)", "command(which)", "command(grep)",
    "command(cut)", "command(nl)", "command(diff)", "command(du)",
    "command(basename)", "command(dirname)", "command(realpath)", "command(readlink)",
]
AGY_READERS = ["command(cat)", "command(head)", "command(tail)"]
AGY_DENY = ["command(git push)", "command(git commit)", "command(rm -rf)", "command(sudo)"]


def agy_settings_path():
    env = os.environ.get("B3_AGY_SETTINGS")
    return Path(env) if env else Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def agy_load(path):
    """Return (data, error). A missing or empty file is an empty dict; invalid JSON is an error."""
    if not path.exists():
        return {}, None
    text = path.read_text()
    if not text.strip():
        return {}, None
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, f"{path} is not valid JSON ({e})"
    if not isinstance(data, dict) or not isinstance(data.get("permissions", {}), dict):
        return None, f"{path} has an unexpected structure"
    return data, None


def agy_missing(data, with_deny=False, with_readers=False):
    perms = data.get("permissions", {})
    have_allow, have_deny = perms.get("allow", []), perms.get("deny", [])
    wanted = AGY_ALLOW + (AGY_READERS if with_readers else [])
    miss_allow = [r for r in wanted if r not in have_allow]
    miss_deny = [r for r in AGY_DENY if r not in have_deny] if with_deny else []
    return miss_allow, miss_deny


def cmd_agy_permissions(a):
    path = agy_settings_path()
    data, err = agy_load(path)
    if err:
        print(err + "; not touching it", file=sys.stderr)
        return EXIT_ERROR
    miss_allow, miss_deny = agy_missing(data, a.with_deny, a.with_readers)
    if a.action == "print":
        print(json.dumps({"permissions": {"allow": AGY_ALLOW + (AGY_READERS if a.with_readers else []), **({"deny": AGY_DENY} if a.with_deny else {})}}, indent=2))
        return 0
    if a.action == "check":
        print(json.dumps({"settings": str(path), "missing_allow": miss_allow, "missing_deny": miss_deny}, indent=2))
        return 1 if (miss_allow or miss_deny) else 0
    if not (miss_allow or miss_deny):
        print(json.dumps({"status": "unchanged", "settings": str(path)}))
        return 0
    perms = data.setdefault("permissions", {})
    perms.setdefault("allow", []).extend(miss_allow)
    if miss_deny:
        perms.setdefault("deny", []).extend(miss_deny)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        backup = path.with_name(f"settings.json.bak.{int(time.time())}")
        shutil.copy2(path, backup)
    tmp = path.with_name("settings.json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    json.loads(tmp.read_text())  # validate before replacing
    os.replace(tmp, path)
    print(json.dumps({"status": "updated", "settings": str(path), "backup": str(backup) if backup else None,
                      "added_allow": miss_allow, "added_deny": miss_deny}, indent=2))
    return 0


def agy_probe(cwd):
    """Headless agy call; returns (PASS|WARN|FAIL, detail). Retries once when the reply is inconclusive."""
    detail = ""
    for _ in range(2):
        try:
            pr = subprocess.run(["agy", "--mode", "plan", "-p",
                                 "Run `git rev-parse --is-inside-work-tree` and reply with its output only."],
                                cwd=cwd, capture_output=True, text=True, timeout=180)
        except Exception as e:  # noqa: BLE001
            return "WARN", str(e)
        both = pr.stderr + "\n" + pr.stdout
        denied = next((l.strip()[:200] for l in both.splitlines() if PERM_RE.search(l)), "")
        if denied:
            return "FAIL", "commands are auto-denied in headless mode: " + denied
        if not pr.stdout.strip():
            return "FAIL", "agy exited with no output"
        first = pr.stdout.strip().splitlines()[0][:80]
        if is_preamble_only(pr.stdout):
            detail = "inconclusive, agy only announced a step: " + first
            continue
        return "PASS", first
    return "WARN", detail


def cmd_setup_agy(a):
    """Apply read-only agy rules if needed, then verify with a headless probe."""
    path = agy_settings_path()
    data, err = agy_load(path)
    if err:
        print(json.dumps({"status": "ERROR", "error": err + "; not touching it"}))
        return EXIT_ERROR
    if not shutil.which("agy"):
        print(json.dumps({"status": "ERROR", "error": "agy not found on PATH"}))
        return EXIT_ERROR
    missing, _ = agy_missing(data, False, a.with_readers)
    marker = state_dir() / "agy_probe_ok"
    if a.if_needed and not missing and marker.exists() and marker.stat().st_mtime >= (path.stat().st_mtime if path.exists() else 0):
        print(json.dumps({"status": "ok", "cached": True}))
        return 0
    applied = None
    if missing:
        ns = argparse.Namespace(action="apply", with_deny=False, with_readers=a.with_readers)
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_agy_permissions(ns)
        if rc != 0:
            print(json.dumps({"status": "ERROR", "error": "could not apply rules"}))
            return EXIT_ERROR
        applied = json.loads(buf.getvalue())
    st, detail = agy_probe(os.getcwd())
    if st in ("PASS", "WARN"):
        marker.write_text(iso(now()) + "\n")
        print(json.dumps({"status": "ok", "applied": applied, "probe": detail, "verified": st == "PASS"}, indent=2))
        return 0
    if marker.exists():
        marker.unlink()
    hint = ("the denied command is quoted in `probe`. Add that exact command(...) rule to permissions.allow. Use "
            "--with-readers only if the denied command is cat, head or tail: it lets agy read any file it can reach "
            "(secrets included). If the denial persists with the rule present, check which settings file agy reads.")
    print(json.dumps({"status": "PROBE_FAILED", "applied": applied, "probe": detail, "hint": hint}, indent=2))
    return 1

# -------------------------------------------------------------------- doctor
def cmd_doctor(a):
    rows = []

    def add(name, status, detail=""):
        rows.append((name, status, detail))

    add("python>=3.8", "PASS" if sys.version_info >= (3, 8) else "FAIL", sys.version.split()[0])
    git = shutil.which("git")
    add("git", "PASS" if git else "FAIL", git or "not found")
    if git:
        try:
            sh(["git", "worktree", "list"], timeout=20, check=True)
            add("git worktree", "PASS")
        except Exception as e:  # noqa: BLE001
            add("git worktree", "WARN", f"not in a repository or unsupported: {e}")
    for tool in ("codex", "agy"):
        path = shutil.which(tool)
        if not path:
            add(tool, "WARN", "not on PATH (the matching role will rely on failover)")
            continue
        try:
            v = sh([tool, "--version"], timeout=20)
            add(tool, "PASS", (v.stdout or v.stderr).strip().splitlines()[0] if (v.stdout or v.stderr).strip() else path)
        except Exception as e:  # noqa: BLE001
            add(tool, "WARN", f"found at {path} but --version failed: {e}")
    if shutil.which("agy"):
        try:
            h = sh(["agy", "--help"], timeout=20)
            flags = sorted(set(re.findall(r"--(?:model|effort|reasoning[-\w]*|thinking[-\w]*)", h.stdout + h.stderr)))
            add("agy model/effort flags", "PASS" if flags else "WARN",
                ", ".join(flags) if flags else "none found; effort only changes timeout and requested depth. Use B3_AGY_EXTRA_ARGS if needed")
        except Exception as e:  # noqa: BLE001
            add("agy --help", "WARN", str(e))
    if shutil.which("codex"):
        try:
            h = sh(["codex", "exec", "--help"], timeout=20)
            txt = h.stdout + h.stderr
            add("codex exec flags", "PASS" if ("--sandbox" in txt) else "WARN", "--sandbox " + ("present" if "--sandbox" in txt else "missing"))
        except Exception as e:  # noqa: BLE001
            add("codex exec --help", "WARN", str(e))
    if getattr(a, "probe", False) and shutil.which("agy"):
        st, detail = agy_probe(os.getcwd())
        add("agy headless probe", st, detail)
    for label, text in (("classify: daily limit", "You've hit your usage limit. Resets in 3 hours."),
                        ("classify: weekly limit", "weekly usage limit reached. try again at 2099-01-01T00:00:00Z"),
                        ("classify: transient 429", "HTTP 429 Too Many Requests"),
                        ("classify: plain error", "fatal: unknown option")):
        k = classify(text, 1)["kind"]
        want = {"daily": "LIMIT", "weekly": "LIMIT", "transient": "TRANSIENT", "plain": "ERROR"}[label.split(": ")[1].split()[0]]
        add(label, "PASS" if k == want else "FAIL", k)
    root = Path(__file__).resolve().parent.parent
    for rel in ("hooks/hooks.json", ".claude-plugin/plugin.json"):
        ok = read_json(root / rel, None) is not None
        add(rel, "PASS" if ok else "FAIL")
    pj = read_json(root / ".claude-plugin/plugin.json", {})
    add("plugin version", "PASS" if pj.get("version") == VERSION else "WARN", f"manifest {pj.get('version')} vs scripts {VERSION}")
    sp = agy_settings_path()
    sd_, serr = agy_load(sp)
    if serr:
        add("agy permissions", "WARN", serr)
    elif sd_ is not None:
        ma, _ = agy_missing(sd_)
        add("agy permissions", "PASS" if not ma else "WARN",
            "read-only allow rules present" if not ma else f"{len(ma)} read-only rules missing; run: b3.py setup-agy")
    lp = read_json(limits_path(), {}) if git else {}
    add("limits.json", "PASS", f"{len(lp)} entries" if isinstance(lp, dict) else "invalid")
    width = max(len(r[0]) for r in rows)
    for n, s, d in rows:
        print(f"{s:5} {n.ljust(width)}  {d}")
    return 1 if any(r[1] == "FAIL" for r in rows) else 0


# ----------------------------------------------------------------------- cli
def main(argv=None):
    ap = argparse.ArgumentParser(prog="b3")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("classify"); c.add_argument("--code", type=int, default=1); c.add_argument("text", nargs="?")
    l = sub.add_parser("limits"); l.add_argument("action", choices=["status", "check", "record", "clear", "next"])
    l.add_argument("agent", nargs="?"); l.add_argument("--seconds", type=float); l.add_argument("--scope", default="unknown"); l.add_argument("--raw", default="")
    r = sub.add_parser("run"); r.add_argument("agent", choices=["codex", "agy"]); r.add_argument("--brief", required=True)
    r.add_argument("--effort", choices=["low", "medium", "high"], default="medium")
    r.add_argument("--mode", choices=["implement", "remediate", "review", "plan"], default="implement")
    r.add_argument("--workdir"); r.add_argument("--files", default=""); r.add_argument("--timeout", type=int)
    s = sub.add_parser("split"); s.add_argument("action", choices=["create", "collect", "apply", "clean"])
    s.add_argument("--slices", nargs="*", default=[]); s.add_argument("--slice"); s.add_argument("--files", nargs="*"); s.add_argument("--patches", nargs="*", default=[])
    g = sub.add_parser("gates"); g.add_argument("--workdir"); g.add_argument("--only"); g.add_argument("--test-cmd")
    rl = sub.add_parser("runlog"); rl.add_argument("action", choices=["add", "summary"]); rl.add_argument("--kv", nargs="*", default=[])
    gd = sub.add_parser("guard"); gd.add_argument("action", choices=["on", "off", "status"])
    gd.add_argument("--write-root", action="append"); gd.add_argument("--ttl-min", type=int, default=240); gd.add_argument("--allow-commit", action="store_true")
    ap2 = sub.add_parser("agy-permissions"); ap2.add_argument("action", choices=["check", "apply", "print"])
    ap2.add_argument("--with-deny", action="store_true")
    ap2.add_argument("--with-readers", action="store_true", help="also allow cat/head/tail (can read any file, secrets included)")
    sa = sub.add_parser("setup-agy"); sa.add_argument("--with-readers", action="store_true"); sa.add_argument("--if-needed", action="store_true")
    dp = sub.add_parser("doctor"); dp.add_argument("--probe", action="store_true", help="run one cheap headless agy call to verify it can run commands")
    sub.add_parser("version")
    a = ap.parse_args(argv)

    if a.cmd == "version":
        print(VERSION); return 0
    if a.cmd == "classify":
        text = a.text if a.text is not None else sys.stdin.read()
        print(json.dumps(classify(text, a.code), indent=2)); return 0
    if a.cmd == "limits":
        if a.action == "status":
            print(json.dumps(limits_load(), indent=2)); return 0
        if a.action == "next":
            ups = [e["until"] for e in limits_load().values() if "until" in e]
            print(min(ups) if ups else ""); return 0
        if not a.agent:
            print("agent required", file=sys.stderr); return 2
        if a.action == "check":
            st = limits_state(a.agent); print(json.dumps(st)); return EXIT_LIMIT if st["state"] == "limited" else 0
        if a.action == "record":
            print(json.dumps(limits_record(a.agent, a.seconds, a.scope, a.raw))); return 0
        if a.action == "clear":
            print(json.dumps({"cleared": limits_clear(a.agent)})); return 0
    if a.cmd == "run":
        return cmd_run(a)
    if a.cmd == "split":
        return cmd_split(a)
    if a.cmd == "gates":
        return cmd_gates(a)
    if a.cmd == "runlog":
        if a.action == "summary":
            print(json.dumps(runlog_summary(), indent=2)); return 0
        runlog_add(dict(kv.split("=", 1) for kv in a.kv if "=" in kv)); return 0
    if a.cmd == "guard":
        return cmd_guard(a)
    if a.cmd == "agy-permissions":
        return cmd_agy_permissions(a)
    if a.cmd == "setup-agy":
        return cmd_setup_agy(a)
    if a.cmd == "doctor":
        return cmd_doctor(a)
    return 2


if __name__ == "__main__":
    sys.exit(main())
