#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""b3: deterministic helpers for the 3brains plugin.

Subcommands: classify, limits, run, split, gates, runlog, guard, agy-permissions, setup-agy, doctor.
Standard library only. No network access. Never commits, pushes or deploys.
"""
import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import tempfile
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

UTC = dt.timezone.utc
VERSION = "0.2.10"

EXIT_OK, EXIT_REFUSED, EXIT_LIMIT, EXIT_TRANSIENT, EXIT_ERROR, EXIT_SCOPE, EXIT_CONFLICT, EXIT_PERMISSION, EXIT_INCOMPLETE = 0, 3, 10, 11, 12, 13, 14, 15, 16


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


def ensure_dir(path):
    reject_link_parents(path)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise OSError(f"unsafe directory: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError(f"unsafe directory: {path}")
    return path


def reject_link_parents(path):
    for parent in path.absolute().parents:
        # macOS exposes these system directories through fixed aliases.
        if sys.platform == "darwin" and parent in (Path("/var"), Path("/tmp"), Path("/etc")):
            continue
        if parent.is_symlink():
            raise OSError(f"unsafe symlinked directory: {parent}")


def regular_path(path):
    """Refuse symlinks and special files, including dangling links."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise OSError(f"not a regular file: {path}")
    return True


def open_file(path, flags):
    reject_link_parents(path)
    regular_path(path)
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"not a regular file: {path}")
    return fd


def read_bytes(path):
    with os.fdopen(open_file(path, os.O_RDONLY), "rb") as f:
        return f.read()


def read_input(path):
    """User-selected input may have a symlinked parent, but not a symlinked file."""
    return read_bytes(path.parent.resolve() / path.name)


@contextlib.contextmanager
def state_lock(directory):
    fd = open_file(directory / ".lock", os.O_RDWR | os.O_CREAT)
    try:
        os.fchmod(fd, 0o600)
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_atomic(path, data, mode=0o600, validate_json=False):
    reject_link_parents(path)
    regular_path(path)
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
        if validate_json:
            json.loads(read_bytes(Path(name)))
        regular_path(path)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def state_dir(cwd=None):
    root = main_root(cwd)
    d = ensure_dir(root / ".3brains")
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    # Serialize the exclude update with other invocations, without nested locks.
    with state_lock(d):
        p = sh(["git", "rev-parse", "--git-path", "info/exclude"], cwd=str(root), timeout=20)
        if p.returncode == 0:
            ex = root / p.stdout.strip()
            reject_link_parents(ex)
            ensure_dir(ex.parent)
            exists = regular_path(ex)
            txt = read_bytes(ex) if exists else b""
            if b".3brains/" not in txt.splitlines():
                mode = stat.S_IMODE(ex.stat().st_mode) if exists else 0o600
                write_atomic(ex, txt + (b"" if not txt or txt.endswith(b"\n") else b"\n") + b".3brains/\n", mode)
    return d


def write_json_atomic(path, obj):
    write_atomic(path, (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode())


def read_state_json(path, default):
    if not regular_path(path):
        return default
    return json.loads(read_bytes(path))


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
# What a provider says when an allowance is used up. A bare "token limit" is not enough: tests, source
# code and context-size errors say that too.
STRONG_RE = re.compile(
    r"\b(?:hit|reached|exceeded|exhausted) your (?!(?:max\w* )?(?:token|context|output|input|time|size|retry|recursion|memory)\b)"
    r"[^\n]{0,40}?\b(?:limits?|quota|capacity|credits?|cap)\b"
    r"|\b(?:usage|quota|(?:daily|weekly|monthly)(?: \w+)?|session|hour|credits?|message)[ _-]limits?(?: have been| has been| was|:)?[ _-]*(?:reached|exceeded|hit)\b"
    r"|\b(?:reached|exceeded|hit) the (?:usage|quota|daily|weekly|monthly)\b[^\n]{0,20}\blimits?\b"
    r"|\b(?:quota|credits?)(?: has been| have been| was|:)?[ _-]*(?:exceeded|exhausted|depleted|reached)\b"
    r"|\bout of (?:usage|credits)\b"
    r"|\binsufficient[_ ]quota\b",
    re.I,
)
RATE_RE = re.compile(r"\brate[ _-]?limit(?:s|ed|ing)?(?:\b|_)|\bratelimit(?:exceeded|reached|error)|resource[ _](?:has been )?exhausted", re.I)
# Test failures, tracebacks, diffs and search results quoted in a transcript are not provider messages.
NOISE_RE = re.compile(
    r"\b(?:Assertion|Value|Type|Key|Name|Index|Attribute|Syntax)Error\b|\bassert\w*\b|\bexpected\b|\bdef \w+\(|\btest_\w+"
    r"|^\s*(?:E\s{2,}|[+\-]\s*\S|#|//|>|FAIL|PASS|ok\b|not ok\b|File \"|\d+[:|](?!\d))"
    r"|^\s*[\w./-]+\.\w{1,5}:\d+"
    r"|[Dd]is[ck] quota|\b(?:Errno|os error) 122\b",  # a full disk quota is a local problem
)
FINAL_LINES = 20  # a CLI prints the error that ended the run at the end of a stream
SERVER_RE = re.compile(
    r"\b(?:http|status|status code|error code|code)\b[ :=/]*[\w.]{0,6}[ :=]*\b(?:429|50[0234])\b"
    r"|\b(?:429|50[0234])\s+(?:too many|service|bad gateway|gateway|internal)"
    r"|too many requests|overloaded|temporarily unavailable|ECONNRESET|ETIMEDOUT|connection reset",
    re.I,
)
UNIT = {"d": 86400, "day": 86400, "days": 86400, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
        "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}
REL_RE = re.compile(
    r"(?:reset|resets|try again|retry|available again|wait)[^\n]{0,30}?((?:\d+(?:\.\d+)?\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![A-Za-z])[\s,]*(?:and\s*)?)+)",
    re.I,
)
ISO_RE = re.compile(
    r"(?:reset|resets|try again|available)[^\n]{0,40}?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)",
    re.I,
)
CLOCK_RE = re.compile(
    r"(?:reset|resets|try again|available)[^\n]{0,30}?"
    r"(?:\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{1,2})(?:st|nd|rd|th)?,?(?: (\d{4}),?)?(?: at)? )?"
    r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])m\b(?:\s*\(?([A-Za-z]+(?:/\w+)?))?",
    re.I,
)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
RETRY_AFTER_RE = re.compile(r"retry[- ]after[:= ]+(\d+)", re.I)
PREAMBLE_RE = re.compile(r"(?i)^(i'll|i will|i'm going to|i am going to|i need to|let me|first,? (?:i'll|i will|let me)|before )")
STRUCT_RE = re.compile(r"(?m)^\s*(#{1,6} |[-*] |\d+[.)] |```)")


def is_preamble_only(text):
    """True when an agent replied with only a short announcement ("I'll check ... before drafting the plan")."""
    t = (text or "").strip()
    return bool(t) and len(t) < 400 and len(t.splitlines()) <= 3 and bool(PREAMBLE_RE.match(t)) and not STRUCT_RE.search(t)


PERM_RE = re.compile(r"cannot prompt|auto-?denied|permission[^\n]{0,30}denied|dangerously-skip-permissions|required (?:a|the) \"?\w+\"? permission", re.I)


def clock_seconds(m, current=None):
    """Seconds until a CLOCK_RE match such as "3:15 PM" or "Dec 24th, 2026 3:15 PM" (local time unless UTC)."""
    month, day, year, hour, minute, half, zone = m.groups()
    utc = bool(zone) and zone.upper() in ("UTC", "GMT")
    if zone and not utc and ("/" in zone or (zone.isupper() and 2 <= len(zone) <= 5)):
        return None  # other zones cannot be resolved on every supported Python
    if not month and re.search(r"\b(?:tomorrow|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", m.group(0), re.I):
        return None
    if not 1 <= int(hour) <= 12:
        return None
    current = current or now()
    local = (current if utc else current.astimezone()).replace(tzinfo=None)
    try:
        at = local.replace(hour=int(hour) % 12 + (12 if half.lower() == "p" else 0), minute=int(minute or 0), second=0, microsecond=0)
        if month:
            at = at.replace(month=MONTHS.index(month.lower()) + 1, day=int(day), year=int(year or at.year))
            if not year and (at - local).days < -180:
                at = at.replace(year=at.year + 1)
        elif (at - local).total_seconds() < -600:
            at += dt.timedelta(days=1)  # that time has passed today, so it means tomorrow
    except ValueError:
        return None
    # attach the zone last, so the offset is the one in force at that moment
    at = at.replace(tzinfo=UTC) if utc else at.astimezone()
    return max(0.0, (at - current).total_seconds())


def parse_reset_seconds(text):
    m = ISO_RE.search(text)
    if m:
        try:
            return max(0.0, (parse_iso(m.group(1)) - now()).total_seconds())
        except ValueError:
            pass
    m = REL_RE.search(text)
    if m:
        total = sum(float(n) * UNIT[u.lower()] for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*([A-Za-z]+)", m.group(1)) if u.lower() in UNIT)
        if total:
            return float(total)
    m = RETRY_AFTER_RE.search(text)
    if m:
        return float(m.group(1))
    m = CLOCK_RE.search(text)
    if m:
        return clock_seconds(m)
    return None


def classify(text, code=1, timed_out=False):
    """Return dict(kind=OK|LIMIT|TRANSIENT|ERROR, scope, reset_seconds, rate_limited, raw)."""
    if code == 0 and not timed_out:
        return {"kind": "OK", "scope": "unknown", "reset_seconds": None, "rate_limited": False, "raw": ""}
    lines = [line[:2000] for line in text.splitlines() if line.strip()][-FINAL_LINES:]

    def find(rx):
        """Index of the last provider message matching rx, or None."""
        return next((i for i in range(len(lines) - 1, -1, -1)
                     if rx.search(lines[i]) and not NOISE_RE.search(lines[i])), None)

    strong, rate, server = (find(rx) is not None for rx in (STRONG_RE, RATE_RE, SERVER_RE))
    at = next((i for i in map(find, (STRONG_RE, RATE_RE, SERVER_RE)) if i is not None), None)
    # the reset time belongs to the message: same line or the few after it
    message = "" if at is None else "\n".join(lines[at:at + 4])
    raw = "" if at is None else lines[at].strip()[:300]
    secs = parse_reset_seconds(message)
    low = message.lower()
    scope = "unknown"
    if "week" in low:
        scope = "weekly"
    elif re.search(r"\bdaily\b|\bday\b|24[ -]?hours?|\b5[ -]?hours?\b", low):
        scope = "daily"
    elif secs is not None:
        scope = "weekly" if secs >= 3 * 86400 else "daily"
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


def classify_run(err, out, code, timed_out):
    """Classify each stream on its own, so that one cannot push out or colour a message in the other."""
    order = ("LIMIT", "TRANSIENT", "ERROR", "OK")
    return min((classify(text, code, timed_out) for text in (err, out)), key=lambda v: order.index(v["kind"]))


# ------------------------------------------------------------------- limits
def limits_path(cwd=None):
    return state_dir(cwd) / "limits.json"


def limits_load(cwd=None):
    data = read_state_json(limits_path(cwd), {})
    return data if isinstance(data, dict) else {}


def limits_record(agent, secs, scope, raw, cwd=None):
    estimated = secs is None
    if estimated:
        secs = 24 * 3600 if scope == "weekly" else 3600
    path = limits_path(cwd)
    with state_lock(path.parent):
        data = read_state_json(path, {})
        data[agent] = {"until": iso(now() + dt.timedelta(seconds=secs)), "scope": scope, "raw": raw, "recorded": iso(now()),
                       "estimated": estimated}
        write_json_atomic(path, data)
    return data[agent]


def limits_clear(agent, cwd=None):
    path = limits_path(cwd)
    with state_lock(path.parent):
        data = read_state_json(path, {})
        if agent in data:
            del data[agent]
            write_json_atomic(path, data)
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
    return {"agent": agent, "state": st, "until": e["until"], "scope": e.get("scope", "unknown"), "raw": e.get("raw", ""),
            "estimated": bool(e.get("estimated"))}


# ------------------------------------------------------------------- runlog
def runlog_add(entry, cwd=None):
    sd = state_dir(cwd)
    entry = dict(entry)
    entry.setdefault("ts", iso(now()))
    with state_lock(sd):
        d = ensure_dir(sd / "runs")
        with os.fdopen(open_file(d / "runs.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND), "a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")


def runlog_summary(cwd=None):
    sd = state_dir(cwd)
    rows = []
    with state_lock(sd):
        d = ensure_dir(sd / "runs")
        p = d / "runs.jsonl"
        if regular_path(p):
            for line in read_bytes(p).splitlines():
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


def fingerprint(path):
    """Content identity of a path: symlink target, or executable bit plus SHA-256. None if missing or not a file."""
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        if not path.is_file():
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return f"{path.stat().st_mode & 0o111:o}:{h.hexdigest()}"
    except OSError:
        try:
            st = path.lstat()
            return f"unreadable:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
        except OSError:
            return "unreadable"


def git_paths(args, cwd):
    """NUL-separated git output as a list. Raises on failure: an unreadable state must not look like a clean one."""
    p = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, capture_output=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(p.stderr).strip()[:300]}")
    return os.fsdecode(p.stdout).split("\0")


def dirty_snapshot(cwd):
    """Map each dirty path (relative to the repo root) to (git status, content fingerprint).

    Status codes alone cannot show an edit to a file that was already dirty.
    """
    root = repo_root(cwd)
    out, items = {}, iter(git_paths(["status", "--porcelain", "-z", "--untracked-files=all"], cwd))
    for item in items:
        if len(item) <= 3:
            continue
        paths = [item[3:]]
        if "R" in item[:2] or "C" in item[:2]:
            paths.append(next(items, ""))  # -z puts the original path in its own field
        for rel in filter(None, paths):
            out[rel] = (item[:2], fingerprint(root / rel))
    return out


def changed_paths(before, after):
    """Paths that differ between snapshots, including dirty files that became clean (reverted edits)."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SNAPSHOT_ERRORS = (RuntimeError, OSError, subprocess.TimeoutExpired)


class WriteCheck:
    """Records the working tree and HEAD before a writing agent runs, and reports what changed since."""

    def __init__(self, cwd, scope):
        self.cwd, self.scope = cwd, scope
        self.head, self.before = self._head(), dirty_snapshot(cwd)

    def _head(self):
        # empty for a repository without commits
        return sh(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=self.cwd, timeout=20).stdout.strip()

    def changed(self):
        """(changed paths, HEAD move or ""). A commit made during the run cannot hide its files."""
        paths, head, moved = set(changed_paths(self.before, dirty_snapshot(self.cwd))), self._head(), ""
        if head != self.head:
            moved = f"{self.head or 'none'} -> {head or 'none'}"
            paths |= set(filter(None, git_paths(["diff", "--name-only", "--no-renames", "-z",
                                                 self.head or EMPTY_TREE, head or EMPTY_TREE], str(repo_root(self.cwd)))))
        return sorted(paths), moved

    def report(self):
        """Return (fields, ok, changed count). ok is None when the check itself could not be done."""
        try:
            paths, moved = self.changed()
        except SNAPSHOT_ERRORS as e:
            return [("SCOPE_CHECK", f"UNVERIFIED: {e}")], None, None
        fields = [("CHANGED_FILES", json.dumps(paths))]
        bad = [p for p in paths if self.scope and not in_scope(p, self.scope)]
        if bad:
            fields.append(("SCOPE_VIOLATION", json.dumps(bad)))
        if moved:
            fields.append(("HEAD_MOVED", moved))
        return fields, not (bad or moved), len(paths)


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


def agy_brief(brief):
    commands = ", ".join(rule[len("command("):-1] for rule in AGY_ALLOW)
    return ("This is a headless run. Any shell command not on the allow list ends the run with no output. "
            f"Allowed commands: {commands}. Prefer built-in file viewing tools. "
            "No pipes, redirects or chaining. Do not create or edit files. Print the full result in the reply.\n\n"
            + brief)


def is_plan_pointer(text):
    t = text.strip()
    if len(t) >= 400 or len(t.splitlines()) > 3 or STRUCT_RE.search(t):
        return False
    plan_file = r"[\w./-]*plan[\w./-]*\.(?:md|txt|rst)"
    if re.fullmatch(rf"(?i)(?:plan\s*:\s*)?`?{plan_file}`?\.?", t):
        return True
    if not re.search(rf"(?i){plan_file}|\bplan\b.*\.(?:md|txt|rst)\b", t, re.S):
        return False
    return bool(re.search(r"(?i)\b(?:created|wrote|written|saved|stored|generated|drafted)\b.*\bplan\b"
                          r"|\b(?:see|read|refer to|find|available|located|is in|is at|can be found)\b", t, re.S))


DRAIN_SECONDS = 5  # how long to wait for remaining output once the agent has ended


class PipeReader(threading.Thread):
    """Collect a pipe in the background, so a process that keeps it open cannot block b3."""

    def __init__(self, pipe):
        super().__init__(daemon=True)
        self.pipe, self.chunks = pipe, []
        self.start()

    def run(self):
        while True:
            try:
                data = os.read(self.pipe.fileno(), 65536)
            except (OSError, ValueError):
                return
            if not data:
                return
            self.chunks.append(data)

    def text(self):
        data = b"".join(list(self.chunks)).decode("utf-8", "replace")
        return data.replace("\r\n", "\n").replace("\r", "\n")


def agent_run(cmd, cwd, timeout, stdin=None):
    """Run an agent. Return (exit code, stdout, stderr, timed out, whether a detached process holds the output)."""
    p, pending, readers = None, None, []
    killed, cleaning = False, False

    def kill_group():
        nonlocal killed
        if p is not None and not killed:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            killed = True

    def interrupted(signum, frame):
        nonlocal pending
        if p is None or cleaning:
            pending = signum  # finish spawning or reaping the process first
        else:
            kill_group()
            raise SystemExit(128 + signum)

    handlers = {}
    source = None
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) != signal.SIG_IGN:  # nohup and similar: stay ignored
                handlers[sig] = signal.signal(sig, interrupted)
        if stdin is not None:
            source = tempfile.TemporaryFile()  # private and unlinked; needs no writer while the agent runs
            source.write(stdin.encode("utf-8"))
            source.seek(0)
        timed_out = False
        try:
            p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL if source is None else source,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, start_new_session=True)
            if pending is not None:
                raise SystemExit(128 + pending)
            readers = [PipeReader(p.stdout), PipeReader(p.stderr)]
            code = p.wait(timeout)
        except subprocess.TimeoutExpired:
            code, timed_out = 124, True
        finally:
            kill_group()
        p.wait()
        deadline = time.monotonic() + DRAIN_SECONDS
        for reader in readers:
            reader.join(max(0.0, deadline - time.monotonic()))
        # only a process that left the group can still hold the pipes; keep what was read
        detached = any(reader.is_alive() for reader in readers)
        return code, readers[0].text(), readers[1].text(), timed_out, detached
    finally:
        cleaning = True
        try:
            if source is not None:
                source.close()
            if p is not None:
                p.wait()
                busy = [reader.pipe for reader in readers if reader.is_alive()]
                for stream in (p.stdout, p.stderr):
                    if stream not in busy:
                        stream.close()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
        if pending is not None:
            raise SystemExit(128 + pending)


def progress(message):
    print(f"[b3] {message}", file=sys.stderr, flush=True)


def build_cmd(agent, mode, effort, brief_text):
    if agent == "codex":
        sandbox = "read-only" if mode == "review" else "workspace-write"
        cmd = ["codex", "exec", "--sandbox", sandbox]
        if os.environ.get("CODEX_MODEL"):
            cmd += ["-m", os.environ["CODEX_MODEL"]]
        cmd += ["-c", f'model_reasoning_effort="{effort}"', "-"]
        return cmd, brief_text
    cmd = ["agy", "--mode", "plan", "-p", agy_brief(brief_text)]
    extra = os.environ.get("B3_AGY_EXTRA_ARGS")
    if extra:
        cmd += shlex.split(extra)
    return cmd, None


def cmd_run(a):
    agent, mode, effort = a.agent, a.mode, a.effort
    workdir = str(Path(a.workdir or os.getcwd()).resolve())
    brief_text = read_input(Path(a.brief)).decode()
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    progress("checking brief, limits and runtime state")
    hits = detect_leaks(brief_text)
    if hits:
        emit([("STATUS", "REFUSED"), ("AGENT", agent), ("REASON", "brief appears to contain credentials: " + ",".join(hits))])
        return EXIT_REFUSED
    st = limits_state(agent, workdir)
    if st["state"] == "limited":
        emit([("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", st["scope"]), ("RESET_AT", st["until"]),
              ("RESET_ESTIMATED", str(st.get("estimated", False)).lower()), ("RAW", st.get("raw", "")), ("NOTE", "cached; agent not invoked")])
        return EXIT_LIMIT
    scale = float(os.environ.get("B3_TIMEOUT_SCALE", "1"))
    base = (CODEX_TIMEOUT if agent == "codex" else AGY_TIMEOUT)[effort]
    timeout = a.timeout or int(base * scale)
    writes = agent == "codex" and mode in ("implement", "remediate")
    check = None
    if writes:
        try:
            check = WriteCheck(workdir, [s for s in a.files.split(",") if s.strip()])
        except SNAPSHOT_ERRORS as e:
            emit([("STATUS", "ERROR"), ("AGENT", agent), ("RAW", f"cannot record the working tree state: {e}"),
                  ("NOTE", "agent not invoked: its changes could not have been checked")])
            runlog_add({"agent": agent, "mode": mode, "effort": effort, "status": "ERROR", "id": run_id}, workdir)
            return EXIT_ERROR
    sd = state_dir(workdir)
    runs = ensure_dir(sd / "runs")
    regular_path(runs / "runs.jsonl")
    progress("working tree state recorded" if check else "run state recorded")
    cmd, stdin = build_cmd(agent, mode, effort, brief_text)
    sandbox = cmd[3] if agent == "codex" else "none (agy permissions)"
    progress(f"starting {agent}: mode={mode if agent == 'codex' else 'plan'}, sandbox={sandbox}, timeout={timeout}s")
    retry_delay = float(os.environ.get("B3_RETRY_DELAY", "30"))
    started = time.time()
    verdict, last, retry_note, detached = None, None, [], False
    for attempt in range(2):
        timed_out = False
        try:
            code, out, err, timed_out, held = agent_run(cmd, workdir, timeout, stdin)
        except FileNotFoundError:
            emit([("STATUS", "ERROR"), ("AGENT", agent), ("EXIT", "127"), ("RAW", f"{cmd[0]} not found on PATH")])
            runlog_add({"agent": agent, "mode": mode, "effort": effort, "status": "ERROR", "id": run_id}, workdir)
            return EXIT_ERROR
        last = (code, out, err, timed_out)
        detached = detached or held
        verdict = classify_run(err, out, code, timed_out)
        if verdict["kind"] != "TRANSIENT" or attempt == 1:
            break
        if check:
            # a second run on top of partial edits could apply the same work twice
            try:
                touched = any(check.changed())
            except SNAPSHOT_ERRORS:
                touched = True
            if held:
                retry_note = [("NOTE", "not retried: a process from the first attempt may still be writing; check it before re-running")]
                break
            if touched:
                retry_note = [("NOTE", "not retried: the agent may have left partial edits; review them before re-running")]
                break
        time.sleep(retry_delay)
    code, out, err, timed_out = last
    dur = round(time.time() - started, 1)
    sd = state_dir(workdir)
    outfile = ensure_dir(sd / "runs") / f"{run_id}.out"
    with os.fdopen(open_file(outfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as f:
        f.write(out + ("\n[stderr]\n" + err if err else ""))
    progress("checking result and working tree changes")
    kind = verdict["kind"]
    if kind == "TRANSIENT" and verdict["rate_limited"] and not retry_note:
        kind = "LIMIT"  # repeated rate limiting is treated as a limit
    entry = {"id": run_id, "agent": agent, "mode": mode, "effort": effort, "duration_s": dur, "exit": code}
    wfields, wok, wcount = check.report() if check else ([], True, None)
    if detached:
        wfields = wfields + [("DETACHED_PROCESS", "a process that left the agent's group kept its output open and may still be running; "
                                                  "check the working tree again before continuing")]
    if wcount is not None:
        entry["files_changed"] = wcount
    if wok is False:
        entry["scope_violation"] = True
    perm_line = next((l.strip()[:300] for l in (err + "\n" + out).splitlines() if PERM_RE.search(l)), "")
    if perm_line and not out.strip():
        fix = (f'python3 "{Path(__file__).resolve()}" agy-permissions apply' if agent == "agy"
               else "grant the agent the permission it needs, then re-run once")
        emit([("STATUS", "PERMISSION_DENIED"), ("AGENT", agent), ("EXIT", code), ("RAW", perm_line), ("FIX", fix),
              ("NOTE", "do not retry with the same settings; failover does not apply (not a usage limit)")] + wfields)
        runlog_add({**entry, "status": "PERMISSION_DENIED"}, workdir)
        return EXIT_PERMISSION
    if code == 0 and not timed_out and not out.strip() and (agent == "agy" or mode == "review"):
        emit([("STATUS", "EMPTY_OUTPUT"), ("AGENT", agent), ("EXIT", code),
              ("RAW", (err.strip().splitlines() or [""])[-1][:300]),
              ("NOTE", "agent exited 0 but produced no output; treated as a failure, not a result")] + wfields)
        runlog_add({**entry, "status": "EMPTY_OUTPUT"}, workdir)
        return EXIT_ERROR
    if code == 0 and not timed_out and agent == "agy" and (is_preamble_only(out) or is_plan_pointer(out)):
        status = "PREAMBLE_ONLY" if is_preamble_only(out) else "NO_PLAN_BODY"
        emit([("STATUS", status), ("AGENT", agent), ("EXIT", code), ("RAW", out.strip()[:300]),
              ("NOTE", "agent printed only an announcement or plan file reference without a plan body. "
                       "Retry once; if it repeats, fail over to another planner")] + wfields)
        runlog_add({**entry, "status": status}, workdir)
        return EXIT_ERROR
    if kind == "LIMIT":
        rec = limits_record(agent, verdict["reset_seconds"], verdict["scope"], verdict["raw"], workdir)
        fields = [("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", rec["scope"]), ("RESET_AT", rec["until"]),
                  ("RESET_ESTIMATED", str(rec["estimated"]).lower()), ("RAW", verdict["raw"])]
        # on a limit the changed files are the partial state handed to the substitute
        emit(fields + [("PARTIAL_STATE" if k == "CHANGED_FILES" else k, v) for k, v in wfields])
        runlog_add({**entry, "status": "LIMIT"}, workdir)
        return EXIT_LIMIT
    if kind in ("TRANSIENT", "ERROR"):
        tail = (err or out)[-1500:]
        emit([("STATUS", "TRANSIENT_FAILED" if kind == "TRANSIENT" else "ERROR"), ("AGENT", agent), ("EXIT", code),
              ("RAW", verdict["raw"] or tail.strip().splitlines()[-1] if tail.strip() else "")] + retry_note + wfields, tail)
        runlog_add({**entry, "status": kind}, workdir)
        return EXIT_TRANSIENT if kind == "TRANSIENT" else EXIT_ERROR
    limits_clear(agent, workdir)
    if wok is None:
        emit([("STATUS", "ERROR"), ("AGENT", agent), ("EXIT", code), ("OUTPUT_FILE", str(outfile)),
              ("NOTE", "agent finished but its changes could not be checked; inspect the working tree, do not re-run blindly")] + wfields)
        runlog_add({**entry, "status": "SCOPE_UNVERIFIED"}, workdir)
        return EXIT_ERROR
    fields = [("STATUS", "OK" if wok else "SCOPE_VIOLATION"), ("AGENT", agent), ("MODE", mode), ("EFFORT", effort), ("DURATION_S", dur), ("OUTPUT_FILE", str(outfile))]
    fields += wfields
    exit_code = EXIT_OK if wok else EXIT_SCOPE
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


def validate_slice(name):
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name) or ".." in name:
        raise ValueError(f"invalid slice name: {name}")


def split_manifest(path, root):
    data = read_state_json(path, {})
    if not isinstance(data, dict):
        raise ValueError("invalid worktree manifest")
    for name, entry in data.items():
        validate_slice(name)
        if (not isinstance(entry, dict) or entry.get("path") != str(wt_path(root, name))
                or not isinstance(entry.get("head"), str)
                or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", entry["head"])
                or "collected" not in entry
                or (entry["collected"] is not None and (not isinstance(entry["collected"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["collected"])))):
            raise ValueError(f"invalid worktree manifest entry: {name}")
    return data


def git_bytes(args, cwd, input_bytes=None, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, input=input_bytes, capture_output=True, timeout=120)
    if check and p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {os.fsdecode(p.stderr).strip()}")
    return p


def registered_worktrees(root):
    return {Path(item[9:]) for item in git_paths(["worktree", "list", "--porcelain", "-z"], root)
            if item.startswith("worktree ")}


def verified_worktree(root, path, registered):
    return (path in registered and not path.is_symlink() and path.is_dir()
            and repo_root(path) == path and main_root(path) == root)


def worktree_head(path):
    return sh(["git", "rev-parse", "HEAD"], cwd=path, check=True).stdout.strip()


def collected_patch(path, head):
    return git_bytes(["diff", "--cached", "--binary", "--no-renames", "--no-color", "--no-ext-diff",
                      "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", head, "--"], path).stdout


def worktree_digest(path, head):
    state = [worktree_head(path), dirty_snapshot(path)]
    digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode())
    digest.update(collected_patch(path, head))
    return digest.hexdigest()


def split_conflict(reason):
    print(json.dumps({"status": "CONFLICT", "error": reason}))
    return EXIT_CONFLICT


def split_create(a, root, manifest, mf, registered):
    if not a.slices or len(set(a.slices)) != len(a.slices):
        raise ValueError("create requires at least one slice and no duplicates")
    head = worktree_head(root)
    dirty = sorted(dirty_snapshot(root))
    res, reused = {}, []
    for name in a.slices:
        path = wt_path(root, name)
        res[name] = str(path)
        if name in manifest:
            if (not verified_worktree(root, path, registered) or manifest[name]["head"] != head
                    or worktree_head(path) != head or dirty_snapshot(path)):
                return split_conflict(f"tracked worktree is dirty, stale or missing: {path}")
            reused.append(name)
        elif path.exists() or path.is_symlink() or path in registered:
            return split_conflict(f"untracked worktree path already exists: {path}")
    created = []
    try:
        for name in a.slices:
            if name in reused:
                continue
            path = wt_path(root, name)
            created.append(path)
            sh(["git", "worktree", "add", "--detach", str(path), head], cwd=root, check=True)
            manifest[name] = {"path": str(path), "head": head, "collected": None}
        if created:
            write_json_atomic(mf, manifest)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        registered = registered_worktrees(root)
        for path in reversed(created):
            if verified_worktree(root, path, registered):
                sh(["git", "worktree", "remove", "--force", str(path)], cwd=root)
        raise
    print(json.dumps({"worktrees": res, "reused": reused, "main_dirty": dirty,
                      "warning": "worktrees start from HEAD; uncommitted changes in main are not included" if dirty else ""}, indent=2))
    return EXIT_OK


def split_collect(a, root, manifest, mf, registered):
    name = a.slice
    path = wt_path(root, name)
    if name not in manifest or not verified_worktree(root, path, registered):
        raise ValueError(f"no tracked worktree for slice {name}")
    head = manifest[name]["head"]
    pf = ensure_dir(mf.parent / "patches") / f"{name}.patch"
    regular_path(pf)
    sh(["git", "add", "-A"], cwd=path, check=True)
    patch = collected_patch(path, head)
    modes = git_paths(["diff", "--cached", "--raw", "--no-renames", "-z", head, "--"], path)
    names = []
    for metadata, filename in zip(modes[::2], modes[1::2]):
        old_mode, new_mode = metadata.split()[:2]
        if old_mode != ":160000" and new_mode == "160000":
            raise ValueError(f"cannot collect nested git repository: {filename}")
        names.append(filename)
    digest = worktree_digest(path, head)
    if (patch != collected_patch(path, head) or any(status[1] != " " for status, _ in dirty_snapshot(path).values())):
        raise ValueError(f"worktree changed during collect: {name}; collect again")
    write_atomic(pf, patch)
    manifest[name]["collected"] = digest
    write_json_atomic(mf, manifest)
    violations = [n for n in names if a.files and not in_scope(n, a.files)]
    print(json.dumps({"slice": name, "files": names, "violations": violations, "patch": str(pf)}, indent=2))
    return EXIT_SCOPE if violations else EXIT_OK


def patch_paths(patch, root):
    paths = set()
    # Git versions may report only the destination of a rename. Reverse numstat
    # supplies the source as well. Handle NUL-delimited rename pairs if present.
    for direction in ([], ["--reverse"]):
        out = git_bytes(["apply", *direction, "--numstat", "-z"], root, patch).stdout
        fields = iter(out.split(b"\0"))
        for field in fields:
            if not field:
                continue
            name = field.split(b"\t", 2)[2]
            names = [name] if name else [next(fields), next(fields)]
            paths.update(os.fsdecode(n) for n in names)
    return paths


def split_apply(a, root):
    seen, overlap, patches = set(), set(), []
    for name in a.patches:
        patch = read_input(Path(name))
        if not patch:
            continue
        try:
            paths = patch_paths(patch, root)
        except (RuntimeError, ValueError, IndexError, StopIteration) as e:
            return split_conflict(str(e))
        overlap.update(seen & paths)
        seen.update(paths)
        patches.append((name, patch))
    if overlap:
        print(json.dumps({"status": "CONFLICT", "reason": "patches touch the same files", "files": sorted(overlap)}))
        return EXIT_CONFLICT
    remaining, skipped = [], []
    for name, patch in patches:
        if (git_bytes(["apply", "--check"], root, patch, check=False).returncode
                and not git_bytes(["apply", "--reverse", "--check"], root, patch, check=False).returncode):
            skipped.append(name)
        else:
            remaining.append((name, patch))
    if remaining:
        combined = b"".join(patch if patch.endswith(b"\n") else patch + b"\n" for _, patch in remaining)
        result = git_bytes(["apply", "--check"], root, combined, check=False)
        if result.returncode:
            return split_conflict(os.fsdecode(result.stderr).strip())
        result = git_bytes(["apply"], root, combined, check=False)
        if result.returncode:
            return split_conflict(os.fsdecode(result.stderr).strip())
    print(json.dumps({"status": "ALREADY_APPLIED" if not remaining else "APPLIED",
                      "patches": [name for name, _ in remaining], "skipped": skipped}))
    return EXIT_OK


def split_clean(a, root, manifest, mf, registered):
    names = list(dict.fromkeys(a.slices or manifest))
    for name in names:
        validate_slice(name)
        path = wt_path(root, name)
        if name not in manifest:
            if path.exists() or path.is_symlink() or path in registered:
                print(f"refusing untracked worktree: {path}", file=sys.stderr)
                return EXIT_REFUSED
            continue
        if not path.exists() and not path.is_symlink():
            continue
        if not verified_worktree(root, path, registered):
            print(f"refusing unsafe or foreign worktree: {path}", file=sys.stderr)
            return EXIT_REFUSED
        entry = manifest[name]
        if not a.force:
            ignored = [item[3:] for item in git_paths(
                ["status", "--porcelain", "-z", "--ignored", "--untracked-files=all"], path)
                if item.startswith("!! ")]
            changed = worktree_head(path) != entry["head"] or dirty_snapshot(path)
            if ignored:
                print(f"refusing worktree with ignored files: {name} ({path}): {json.dumps(ignored[:5])}",
                      file=sys.stderr)
            uncollected = changed and entry["collected"] != worktree_digest(path, entry["head"])
            if uncollected:
                print(f"refusing worktree with uncollected edits: {name} ({path})", file=sys.stderr)
            if ignored or uncollected:
                return EXIT_REFUSED
    removed = []
    for name in names:
        if name not in manifest:
            continue
        path = wt_path(root, name)
        if path.exists() or path.is_symlink():
            if not verified_worktree(root, path, registered):
                print(f"refusing unsafe or foreign worktree: {path}", file=sys.stderr)
                return EXIT_REFUSED
        if path in registered:
            sh(["git", "worktree", "remove", "--force", str(path)], cwd=root, check=True)
        del manifest[name]
        write_json_atomic(mf, manifest)
        removed.append(name)
    print(json.dumps({"status": "CLEANED", "slices": removed}))
    return EXIT_OK


def cmd_split(a):
    root = main_root()
    for name in ([a.slice] if a.action == "collect" else a.slices):
        validate_slice(name)
    if a.action == "create":
        common = sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], check=True).stdout.strip()
        main = git_paths(["worktree", "list", "--porcelain", "-z"], os.getcwd())[0]
        if Path(common) != root / ".git" or main != f"worktree {root}":
            raise ValueError("split create requires a main worktree with its own .git directory (no separate git dir or submodule)")
    sd = state_dir(root)
    with state_lock(sd):
        if a.action == "apply":
            return split_apply(a, root)
        mf = sd / "worktrees.json"
        manifest = split_manifest(mf, root)
        registered = registered_worktrees(root)
        if a.action == "create":
            return split_create(a, root, manifest, mf, registered)
        if a.action == "collect":
            return split_collect(a, root, manifest, mf, registered)
        if a.action == "clean":
            return split_clean(a, root, manifest, mf, registered)
    return EXIT_ERROR


# --------------------------------------------------------------------- gates
def run_command(cmd, cwd, timeout=900):
    """(exit code or None on timeout, combined output)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout + "\n" + p.stderr
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"


def run_gate(name, cmd, cwd, timeout=900):
    try:
        code, output = run_command(cmd, cwd, timeout)
    except OSError as e:
        return {"name": name, "status": "skipped", "detail": str(e)}
    return {"name": name, "status": "pass" if code == 0 else "fail", "detail": last_lines(output)}


def last_lines(output):
    return "\n".join(output.strip().splitlines()[-15:])


# How pytest, unittest, go, cargo and node report that nothing ran, and that something did.
NO_TESTS_RE = re.compile(r"^(?:=+ )?no tests ran\b|^Ran 0 tests in |^NO TESTS RAN|\[no test files\]|\[no tests to run\]"
                         r"|^running 0 tests$|^\S+ tests 0$", re.M)
TESTS_RAN_RE = re.compile(r"^Ran [1-9]\d* tests? in |\b[1-9]\d* (?:passed|failed)\b|^running [1-9]\d* tests?$"
                          r"|^(?:ok|FAIL)[ \t]+\S+[ \t]+(?:\(cached\)|[\d.]+s)(?!.*\[no tests to run\])|^\S+ tests [1-9]\d*$", re.M)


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


GATES_CONFIG = ".3brains.json"


def configured_test_cmd(cwd):
    """(command, directory) from the project's .3brains.json, looked up in cwd then in the repo root."""
    for d in dict.fromkeys((Path(cwd), repo_root(cwd))):
        path = d / GATES_CONFIG
        if not path.exists():
            continue
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cmd = cfg.get("test_cmd") if isinstance(cfg, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError(f'{path}: expected {{"test_cmd": "<command>"}}')
        return cmd, str(d)
    return None


def python_test_cmd(p):
    """(command or None, reason the tests cannot all run); (None, "") when there are no Python tests."""
    def tests_in(files):
        return [f for f in files if f.is_file() and re.fullmatch(r"test.*\.py|.*_test\.py", f.name)]

    tests = p / "tests"
    in_dir = tests_in(tests.rglob("*.py")) if tests.is_dir() else []
    at_root = tests_in(p.glob("*.py"))
    files = in_dir + at_root
    if not files and not (p / "pytest.ini").exists() and not (p / "pyproject.toml").exists():
        return None, ""
    py = shlex.quote(sys.executable)
    if shutil.which("pytest") or _has_module("pytest"):
        return f"{py} -m pytest -q", ""
    texts = {f: f.read_text(encoding="utf-8", errors="replace") for f in files}
    if any(re.search(r"^\s*(?:import|from)\s+pytest\b", t, re.M) for t in texts.values()):
        return None, "the tests need pytest, which is not installed"
    if not any(re.search(r"^\s*(?:import|from)\s[^\n#]*\bunittest\b", t, re.M) for t in texts.values()):
        return None, "no unittest tests found and pytest is not installed"

    def missed(f):
        """unittest discovery skips other names, folders that are not packages, and plain test functions."""
        folders = [d for d in f.parents if tests in d.parents] if f in in_dir else []
        return (not re.fullmatch(r"test\w*\.py", f.name) or any(not (d / "__init__.py").exists() for d in folders)
                or bool(in_dir) and f in at_root or bool(re.search(r"^(?:async )?def test", texts[f], re.M)))

    left = sorted(str(f.relative_to(p)) for f in files if missed(f))
    reason = f"unittest does not run all tests in: {', '.join(left[:5])}" + (" and more" if len(left) > 5 else "") if left else ""
    start = " -s tests" + (" -t ." if (tests / "__init__.py").exists() else "") if in_dir else ""
    return f"{py} -m unittest discover{start}", reason


def tests_gate(a, cwd):
    p = Path(cwd)
    cmd, where, reason = a.test_cmd, cwd, ""
    if not cmd:
        cmd, where = configured_test_cmd(cwd) or (None, cwd)
    if not cmd:
        pj = read_json(p / "package.json", {})
        if (pj.get("scripts") or {}).get("test"):
            cmd = "npm test --silent"
        else:
            cmd, reason = python_test_cmd(p)
    if not cmd:
        if (p / "go.mod").exists():
            cmd = "go test ./..."
        elif (p / "Cargo.toml").exists():
            cmd = "cargo test"
        elif (p / "Makefile").exists() and re.search(r"^test:", (p / "Makefile").read_text(), re.M):
            cmd = "make test"
    if not cmd:
        return {"name": "tests", "status": "skipped", "detail": (reason or "no test command detected")
                + f"; pass --test-cmd or set test_cmd in {GATES_CONFIG}"}
    code, output = run_command(cmd, where)
    result = {"name": "tests", "status": "pass" if code == 0 else "fail", "detail": last_lines(output), "command": cmd}
    ran = TESTS_RAN_RE.search(output)
    if code in (0, 5) and not ran and NO_TESTS_RE.search(output):  # 5: pytest, and unittest from Python 3.12
        result.update(status="skipped", detail="the test command found no tests\n" + result["detail"])
    elif code == 0 and reason:
        result.update(status="skipped", detail=reason + "\n" + result["detail"])
    elif code == 0 and not ran:
        result["note"] = "the command succeeded, but its output does not show whether any test ran"
    return result


GATES = ("tests", "lint", "secrets", "sast", "audit")


def cmd_gates(a):
    cwd = str(Path(a.workdir or os.getcwd()).resolve())
    only = {n.strip() for n in a.only.split(",") if n.strip()} if a.only is not None else None
    if only is not None and (not only or only - set(GATES)):
        raise ValueError(f"--only: unknown or missing gate {', '.join(sorted(only - set(GATES)))}; choose from {', '.join(GATES)}")
    results = []

    def want(n):
        return only is None or n in only

    if want("tests"):
        results.append(tests_gate(a, cwd))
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
            if not any(r["name"].startswith("audit") for r in results):
                results.append({"name": "audit", "status": "skipped", "detail": "no audit tool matches this project"})
        else:
            results.append({"name": "audit", "status": "skipped",
                            "detail": "dependency audits need network; set B3_ALLOW_NETWORK_AUDIT=1 to enable"})
    failed = [r["name"] for r in results if r["status"] == "fail"]
    skipped = [r["name"] for r in results if r["status"] == "skipped"]
    # lint, SAST and audits are optional; a run without tests, or without any result, proves too little to pass
    status = "FAIL" if failed else "INCOMPLETE" if "tests" in skipped or len(skipped) == len(results) else "PASS"
    print(json.dumps({"status": status, "failed": failed, "skipped": skipped, "results": results}, indent=2))
    return {"FAIL": 1, "INCOMPLETE": EXIT_INCOMPLETE, "PASS": EXIT_OK}[status]


def _has_module(name):
    try:
        __import__(name)
        return True
    except ImportError:
        return False


# --------------------------------------------------------------------- guard
def cmd_guard(a):
    sd = state_dir()
    path = sd / "guard.json"
    with state_lock(sd):
        if a.action == "on":
            roots = [str(Path(r).resolve()) for r in (a.write_root or [])] or [str(main_root())]
            cfg = {"expires": iso(now() + dt.timedelta(minutes=a.ttl_min)), "allow_commit": bool(a.allow_commit), "write_roots": roots}
            write_json_atomic(path, cfg)
            print(json.dumps(cfg))
        elif a.action == "off":
            if path.exists() or path.is_symlink():
                path.unlink()
            print(json.dumps({"guard": "off"}))
        else:
            print(json.dumps(read_state_json(path, {"guard": "off"})))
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


def agy_target(path):
    path = path.resolve(strict=path.is_symlink())
    regular_path(path)
    return path


def agy_load(path):
    """Return (data, error). A missing or empty regular file is an empty dict."""
    try:
        path = agy_target(path)
        text = read_bytes(path).decode() if regular_path(path) else ""
        data = json.loads(text) if text.strip() else {}
    except (OSError, ValueError, RuntimeError) as e:
        return None, f"cannot read settings {path}: {e}"
    if not isinstance(data, dict) or not isinstance(data.get("permissions", {}), dict):
        return None, f"{path} has an unexpected structure"
    perms = data.get("permissions", {})
    if any(not isinstance(perms.get(key, []), list) for key in ("allow", "deny")):
        return None, f"{path} permissions.allow and permissions.deny must be lists"
    return data, None


def agy_missing(data, with_deny=False, with_readers=False):
    perms = data.get("permissions", {})
    have_allow, have_deny = perms.get("allow", []), perms.get("deny", [])
    wanted = AGY_ALLOW + (AGY_READERS if with_readers else [])
    miss_allow = [r for r in wanted if r not in have_allow]
    miss_deny = [r for r in AGY_DENY if r not in have_deny] if with_deny else []
    return miss_allow, miss_deny


def cmd_agy_permissions(a):
    lock = state_lock(state_dir()) if a.action == "apply" else contextlib.nullcontext()
    with lock:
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
        target = agy_target(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        mode = 0o600
        if regular_path(target):
            mode = stat.S_IMODE(target.stat().st_mode)
            original = read_bytes(target)
            fd, name = tempfile.mkstemp(dir=str(target.parent), prefix=f"{target.name}.bak.")
            backup = Path(name)
            try:
                with os.fdopen(fd, "wb") as f:
                    os.fchmod(f.fileno(), mode)
                    f.write(original)
            except BaseException:
                backup.unlink()
                raise
        write_atomic(target, (json.dumps(data, indent=2) + "\n").encode(), mode, validate_json=True)
        print(json.dumps({"status": "updated", "settings": str(path), "backup": str(backup) if backup else None,
                          "added_allow": miss_allow, "added_deny": miss_deny}, indent=2))
        return 0


def agy_probe(cwd):
    """Headless probe; retry once when the actual answer is inconclusive."""
    expected = sh(["git", "rev-parse", "--is-inside-work-tree"], cwd=cwd, timeout=20).stdout.strip() or "false"
    detail = ""
    for _ in range(2):
        try:
            code, out, err, timed_out, _ = agent_run(
                ["agy", "--mode", "plan", "-p", agy_brief(
                    "Run `git rev-parse --is-inside-work-tree` and reply with its output only.")], cwd, 180)
        except OSError as e:
            detail = str(e)
            continue
        denied = next((l.strip()[:200] for l in (err + "\n" + out).splitlines() if PERM_RE.search(l)), "")
        if denied:
            return "FAIL", "commands are auto-denied in headless mode: " + denied
        if code == 0 and not timed_out and expected in ("true", "false") and expected in [line.strip().strip("`") for line in out.splitlines()]:
            return "PASS", expected
        detail = "inconclusive probe: " + (out.strip().splitlines() or [f"exit {code}"])[0][:80]
    return "WARN", detail


def probe_stamp(path):
    target = agy_target(path)
    return "PASS " + hashlib.sha256(os.fsencode(target) + b"\0" + read_bytes(target)).hexdigest() + "\n"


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
    regular_path(marker)
    if (a.if_needed and not missing and marker.exists()
            and read_bytes(marker) == probe_stamp(path).encode()
            and marker.stat().st_mtime >= path.stat().st_mtime):
        print(json.dumps({"status": "ok", "cached": True}))
        return 0
    applied = None
    if missing:
        ns = argparse.Namespace(action="apply", with_deny=False, with_readers=a.with_readers)
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cmd_agy_permissions(ns)
        if rc != 0:
            print(json.dumps({"status": "ERROR", "error": "could not apply rules"}))
            return EXIT_ERROR
        applied = json.loads(buf.getvalue())
    before = probe_stamp(path)
    st, detail = agy_probe(os.getcwd())
    with state_lock(marker.parent):
        if st == "PASS" and before != probe_stamp(path):
            st, detail = "WARN", "inconclusive probe: settings changed during verification"
        regular_path(marker)
        if st == "PASS":
            write_atomic(marker, before.encode())
        elif marker.exists():
            marker.unlink()
    if st in ("PASS", "WARN"):
        print(json.dumps({"status": "ok", "applied": applied, "probe": detail, "verified": st == "PASS"}, indent=2))
        return 0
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
    lp = limits_load() if git else {}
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
    s.add_argument("--force", action="store_true"); s.add_argument("--slices", nargs="*", default=[]); s.add_argument("--slice"); s.add_argument("--files", nargs="*"); s.add_argument("--patches", nargs="*", default=[])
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
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"b3: {e}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
