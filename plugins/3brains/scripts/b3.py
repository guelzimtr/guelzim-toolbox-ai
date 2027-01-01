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

from guard import SECRET_BASENAMES, load_cfg, secret_name

try:
    import fcntl
except ImportError:
    fcntl = None

UTC = dt.timezone.utc
VERSION = "0.8.0"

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


def sh(cmd, cwd=None, timeout=120, check=False, input_text=None, env=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=input_text, env=env)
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
PRIVATE_HEADER = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
LEAK_RULES = [
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private-key", PRIVATE_HEADER),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("google-key", re.compile(r"\bAIza[\w-]{35}(?![\w-])")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("api-key-sk", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    # A name starts only where a run of name characters starts, and spaces are bounded: this keeps the search linear.
    # Other keys (cache_key, sort_key), bare tokens, pagination and CSRF tokens often hold ordinary words.
    # A value of letters only, in any case, is ordinary for these keys. For a token it must be lowercase.
    ("assigned-secret", re.compile(
        r"""(?i)(?<![\w-])(?:(?:[\w-]*[_-])?(?:password|passwd|secret|api[_-]?key"""
        r"""|(?:access|account|auth|client|encryption|master|private|secret|service|signing|ssh|deploy|session|webhook|license)[_-]key)"""
        r"""|(?!(?:(?:page|next|next_page|continuation|csrf)[_-])?token['"]?\s{0,20}[:=]\s{0,20}['"](?-i:[a-z]+(?:[_.:/-][a-z]+)*)['"])"""
        r"""(?:[\w-]*[_-])?token"""
        r"""|[\w-]*[_-]key(?!['"]?\s{0,20}[:=]\s{0,20}['"](?:[a-z]+|\d{1,3})(?:[_.:/-](?:[a-z]+|\d{1,3}))*['"]))\b"""
        r"""\s{0,20}['"]?\s{0,20}[:=]\s{0,20}['"][^'"\s]{8,}['"]""")),
    ("env-secret", re.compile(r"(?m)^[ \t]*(?:export[ \t]+)?(?=[A-Z])[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)[ \t]*=[ \t]*"
                              r"(?=[\w.+~-]*[0-9])(?=[\w.+~-]*[a-zA-Z])[a-zA-Z0-9_.+~-]{12,}(?=[ \t]*(?:#|$|\r))")),
]


def redact(text):
    # Consume complete blocks first. For a cut-off block stop at ordinary prose.
    parts, pos = [], 0
    for header in PRIVATE_HEADER.finditer(text):
        if header.start() < pos:
            continue
        parts.extend((text[pos:header.start()], "[REDACTED:private-key]"))
        pos = header.end()
        end = header.group().replace("BEGIN", "END")
        stop = text.find(end, pos)
        if stop >= 0:
            pos = stop + len(end)
        else:
            pos = re.compile(r"(?:[ \t]*\r?\n(?:[A-Za-z0-9+/=_-]+|(?:Version|Comment):[^\n]*|[ \t]*)(?=\r?\n|$))*").match(text, pos).end()
    text = "".join(parts) + text[pos:]
    for name, rx in LEAK_RULES:
        text = rx.sub("[REDACTED:" + name + "]", text)
    return text


def error_line(error):
    """One line for a status field: redacted first, so that cutting cannot leave part of a secret."""
    return " ".join(redact(str(error)).split())[:300]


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


def is_short(text):
    """A few lines without structure: a remark, not a plan or a review."""
    t = text.strip()
    return bool(t) and len(t) < 400 and len(t.splitlines()) <= 3 and not STRUCT_RE.search(t)


def is_preamble_only(text):
    """True when an agent replied with only a short announcement ("I'll check ... before drafting the plan")."""
    return is_short(text or "") and bool(PREAMBLE_RE.match(text.strip().replace("\u2019", "'")))


PERM_RE = re.compile(r"cannot prompt|auto-?denied|permission[^\n]{0,30}denied|dangerously-skip-permissions|required (?:a|the) \"?\w+\"? permission", re.I)


def final_lines(text):
    return [line for line in text.splitlines() if line.strip()][-FINAL_LINES:]


def last_match(lines, rx):
    """Index of the last provider message matching rx, or None."""
    return next((i for i in range(len(lines) - 1, -1, -1) if rx.search(lines[i]) and not NOISE_RE.search(lines[i])), None)


def permission_line(text):
    """The permission error near the end of a stream, or "" when there is none or a later line reports a limit."""
    lines = final_lines(text)
    at = last_match(lines, PERM_RE)
    if at is None or any(last_match(lines[at + 1:], rx) is not None for rx in (STRONG_RE, RATE_RE)):
        return ""
    return lines[at].strip()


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
    lines = final_lines(text)
    found = [last_match(lines, rx) for rx in (STRONG_RE, RATE_RE, SERVER_RE)]
    strong, rate, server = (i is not None for i in found)
    at = next((i for i in found if i is not None), None)
    # the reset time belongs to the message: same line or the few after it
    message = "" if at is None else "\n".join(lines[at:at + 4])
    raw = ""
    if at is not None:
        safe = redact(text).splitlines()
        rx = STRONG_RE if strong else RATE_RE if rate else SERVER_RE
        raw = next((line.strip()[:300] for line in reversed(safe)
                    if rx.search(line) and not NOISE_RE.search(line)), "[REDACTED]")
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


def classify_run(err, out, code, timed_out, reply_required=False):
    """Classify each stream on its own, so that one cannot push out or colour a message in the other."""
    if reply_required and code == 0 and not timed_out:
        reply = out if out.strip() else err
        if len(reply) < 400 and "`" not in reply and not STRUCT_RE.search(reply):
            lines = [line.strip() for line in reply.splitlines() if line.strip()]
            if 1 <= len(lines) <= 4 and not any(NOISE_RE.search(line) for line in lines):
                first = re.sub(r"^(?:Error:\s*)?(?:(?:You(?: have|['\u2019]ve| are)?|Your|Individual)\s+|\d+-)?", "", lines[0], flags=re.I)
                match = STRONG_RE.match(first)
                if match:
                    # The strong pattern stops at "credit" or "quota" in compound limits.
                    lines[0] = re.sub(r"^(?: limits?\b)?[ .,:;!-]*", "", first[match.end():], flags=re.I)
                follow = r"(?:please )?(?:resets?|upgrade|visit(?= https?://)|retry(?=\s+(?:later|after|in|at)\b|(?:\s*[.!?])?$)|try again|wait|available again|check your plan|increase your)\b(?:[^.!?]|[.!?](?=\S))*[.!?]?"
                if match and all(re.fullmatch(follow, line, re.I)
                                 for line in lines if line):
                    verdict = classify(reply, 1)
                    if verdict["kind"] == "LIMIT":
                        return verdict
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
        data[agent] = {"until": iso(now() + dt.timedelta(seconds=secs)), "scope": scope, "raw": redact(raw), "recorded": iso(now()),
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


TASK_ID = re.compile(r"t[0-9]{8}T[0-9]{6}-[a-f0-9]{6}")
POLICY = {"S": {"planner": None, "implementer": "claude"},
          "M": {"planner": "claude", "implementer": "codex"},
          "L": {"planner": "agy", "implementer": "codex"}}
CLASSES = tuple(POLICY)
RESULTS = ("accepted", "rejected", "reverted")
METRICS = ("tokens_reported", "tokens_estimated", "duration_s")


def read_log(cwd=None):
    sd = state_dir(cwd)
    rows, bad = [], 0
    with state_lock(sd):
        p = ensure_dir(sd / "runs") / "runs.jsonl"
        if regular_path(p):
            for line in read_bytes(p).splitlines():
                try:
                    row = json.loads(line.decode())
                except (ValueError, RecursionError):
                    row = None
                if isinstance(row, dict):
                    rows.append(row)
                else:
                    bad += 1
    return rows, bad


def tasks(rows):
    return {r["task"]: r["class"] for r in rows if r.get("event") == "task"
            and isinstance(r.get("task"), str) and TASK_ID.fullmatch(r["task"]) and r.get("class") in CLASSES}


def round_limit(a, cwd=None):
    rows = read_log(cwd)[0]
    limit = 3
    extra = 0
    for row in rows:
        if row.get("task") != a.task:
            continue
        if row.get("event") == "task" and row.get("class") in CLASSES:
            n = row.get("max_rounds")
            limit = n if type(n) is int and n in (1, 3) else 3
        if row.get("event") == "extend":
            n = row.get("rounds")
            if type(n) is int and 1 <= n <= 10:
                extra += n
    return limit + extra


class RoundLimit(ValueError):
    pass


def check_round(a):
    """Resolve the task before any work starts, and refuse a round above its limit."""
    if a.task is not None:
        task_fields(a, a.workdir)
        limit = round_limit(a, a.workdir)
        if a.round > limit:
            raise RoundLimit(advice(a, limit))


def advice(a, limit):
    where = "above" if a.round > limit else "at"
    return (f"round {a.round} is {where} the limit of {limit} for this task: stop, report the open findings "
            f"to the user, and continue only if the user agrees, with `b3 runlog extend --task {a.task} --rounds 1`")


def task_fields(a, cwd=None):
    if vars(a).get("task") is None:
        return {}
    if not TASK_ID.fullmatch(a.task):
        raise ValueError("malformed task id, expected tYYYYMMDDTHHMMSS-abcdef")
    size = tasks(read_log(cwd)[0]).get(a.task)
    if not size:
        raise ValueError("unknown task id in runs.jsonl")
    return {"task": a.task, "class": size}


def runlog_summary(cwd=None):
    rows, _ = read_log(cwd)
    by = {}
    for r in rows:
        if r.get("event") in ("task", "route", "limited", "extend", "usage", "review", "gates", "outcome"):
            continue
        agent, status = r.get("agent", "?"), r.get("status", "?")
        if isinstance(agent, str) and isinstance(status, str):
            key = agent + ":" + status
            by[key] = by.get(key, 0) + 1
    return {"total": len(rows), "by_agent_status": dict(sorted(by.items())),
            "failovers": sum(1 for r in rows if r.get("event") == "failover")}


def attempt_tokens(agent, input_chars, out, err):
    if agent == "codex":
        for stream in (err, out):
            tail = [line for line in stream.splitlines() if line.strip()][-2:]
            if len(tail) == 2 and tail[0] == "tokens used" and re.fullmatch(
                    r"[0-9]{1,18}|[0-9]{1,3}([,. ])[0-9]{3}(?:\1[0-9]{3}){0,4}", tail[1]):
                return int(re.sub("[,. ]", "", tail[1])), "reported"
    return (input_chars + len(out) + 3) // 4, "estimated"


def add_usage(group, agent, row):
    stats = group.setdefault(agent, dict.fromkeys(METRICS))
    stats["runs"] = stats.get("runs", 0) + 1
    source, tokens = row.get("tokens_source"), row.get("tokens")
    if source in ("reported", "estimated") and type(tokens) is int and 0 <= tokens <= 10**20:
        key = "tokens_" + source
        stats[key] = (stats[key] or 0) + tokens
    duration = row.get("duration_s")
    if type(duration) in (int, float) and 0 <= duration <= 10**12:
        stats["duration_s"] = round((stats["duration_s"] or 0) + duration, 6)


def runlog_cost(cwd=None):
    rows, bad = read_log(cwd)
    sizes = tasks(rows)
    routed = set()
    outcomes, rounds, agents = {}, {}, {}
    seen = {key: set() for key in ("outcome", "claude_usage", "gates", "review")}
    missing = dict(unreadable_lines=bad, runs_without_task=0, runs_without_tokens=0)
    classes, finished = {}, {}
    for size in (*CLASSES, "unknown"):
        classes[size] = dict.fromkeys(("tasks", *RESULTS, "no_outcome", "rework_rounds",
                                       "gate_failures", "limit_hits", "claude_routes"), 0)
        classes[size]["by_agent"] = {}
        finished[size] = {}
    runs = []
    previous, reviews = {}, {}
    for row in rows:
        task, event = row.get("task"), row.get("event")
        if not isinstance(task, str) or not TASK_ID.fullmatch(task):
            task = None
        if task:
            sizes.setdefault(task, "unknown")
        size = sizes.get(task, "unknown")
        bucket = classes[size]
        n = row.get("round")
        if task and type(n) is int and 0 <= n <= 99:
            rounds[task] = max(rounds.get(task, 0), n)
        if event == "route" and task:
            routed.add(task)
        elif event == "outcome" and task and row.get("result") in RESULTS:
            outcomes[task] = row["result"]
            seen["outcome"].add(task)
        elif event in ("gates", "review") and task:
            seen[event].add(task)
            bucket["gate_failures"] += event == "gates" and row.get("status") == "FAIL"
        elif (event == "usage" and row.get("agent") == "claude") or (
                event is None and row.get("agent") in ("codex", "agy")):
            agent = row["agent"]
            if agent == "claude" and type(row.get("tokens")) is int and 0 <= row["tokens"] <= 10**20:
                seen["claude_usage"].add(task)
                key = task, str(row.get("role")), str(row.get("name"))
                total = row["tokens"]
                prior = previous.get(key, 0)
                if row.get("continued") is True and prior <= total:
                    row = dict(row, tokens=total - prior)
                previous[key] = total
            if (agent == "claude" and row.get("role") == "reviewer") or (
                    agent != "claude" and row.get("mode") == "review"):
                phase = "later" if type(n) is int and n > 0 else "first"
                add_usage(reviews.setdefault(agent, {}), phase, row)
            missing["runs_without_task"] += task is None
            missing["runs_without_tokens"] += (type(row.get("tokens")) is not int or
                                               not 0 <= row["tokens"] <= 10**20 or row.get("tokens_source") not in ("estimated", "reported"))
            add_usage(agents, agent, row)
            add_usage(bucket["by_agent"], agent, row)
            bucket["limit_hits"] += row.get("limit_hit") is True
            runs.append((task, size, agent, row))
    for task, size in sizes.items():
        bucket = classes[size]
        bucket["tasks"] += 1
        bucket["claude_routes"] += task in routed
        bucket[outcomes.get(task, "no_outcome")] += 1
        bucket["rework_rounds"] += rounds.get(task, 0)
    for task, size, agent, row in runs:
        if task in outcomes:
            add_usage(finished[size], agent, row)
    for key, ids in seen.items():
        missing["without_" + key] = sorted(sizes.keys() - ids)
    costs = {}
    for size, bucket in classes.items():
        count = bucket["accepted"]
        costs[size] = {agent: {key: value / count if value is not None else None
                               for key, value in stats.items() if key in METRICS}
                       for agent, stats in finished[size].items()} if count else None
    return dict(reviews=reviews, by_class=classes, by_agent=agents, per_accepted_change=costs, missing=missing,
                notes=["Estimated tokens are a lower bound because they omit files read by agents.",
                       "Tokens of different agents are not comparable. There is no total over agents."])


def bounded(value):
    if not re.fullmatch("[0-9]{1,12}", value):
        raise argparse.ArgumentTypeError("expected a non-negative integer up to 999999999999")
    return int(value)


def name_option(value):
    try:
        validate_slice(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return value


def log_parser(rl):
    actions = rl.add_subparsers(dest="action", required=True)
    actions.add_parser("add").add_argument("--kv", nargs="*", default=[])
    actions.add_parser("summary")
    actions.add_parser("cost")
    task = actions.add_parser("task")
    task.add_argument("--lite", action="store_true")
    extend = actions.add_parser("extend")
    extend.add_argument("--rounds", required=True, type=int, choices=range(1, 11))
    task.add_argument("--class", choices=CLASSES, required=True)
    review = actions.add_parser("review")
    review.add_argument("--verdict", required=True, choices=["APPROVED", "APPROVED_WITH_COMMENTS", "CHANGES_REQUIRED"])
    review.add_argument("--blocking", type=bounded)
    usage = actions.add_parser("usage")
    usage.add_argument("--continued", action="store_true", default=None)
    usage.add_argument("--name", type=name_option)
    usage.add_argument("--role", required=True, choices=["implementer", "reviewer", "planner", "orchestrator"])
    usage.add_argument("--tokens", required=True, type=bounded)
    usage.add_argument("--duration", dest="duration_s", type=bounded)
    usage.add_argument("--model", choices=["sonnet", "opus", "haiku", "fable"])
    usage.add_argument("--effort", choices=["low", "medium", "high"])
    outcome = actions.add_parser("outcome")
    outcome.add_argument("--result", required=True, choices=RESULTS)
    route = actions.add_parser("route")
    route.add_argument("--role", required=True, choices=["planner", "implementer"])
    route.add_argument("--reason", required=True, choices=["user", "no-code", "unavailable", "split", "other"])
    route.add_argument("--detail")
    for parser in (review, usage, outcome, extend, route):
        parser.add_argument("--task", required=True)
    for parser in (review, usage):
        parser.add_argument("--round", type=int, choices=range(100), metavar="0..99", required=parser is review)


def agent_states():
    agents = {}
    for agent in ("codex", "agy"):
        state = limits_state(agent)
        agents[agent] = (dict(state="limited", until=state["until"]) if state["state"] == "limited"
                         else dict(state="available"))
    return agents


def log_event(a):
    if a.action == "route":
        if a.reason in ("other", "unavailable") and not (a.detail or "").strip():
            raise ValueError("--detail required for " + a.reason)
        if a.detail is not None and (len(a.detail) > 200 or a.detail.splitlines() != [a.detail]
                                     or detect_leaks(a.detail)):
            raise ValueError("--detail must be one line of at most 200 characters without credentials")
    if a.action == "task":
        agents = agent_states()
        entry = {"task": time.strftime("t%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:6], "class": vars(a)["class"],
                 "max_rounds": 1 if a.lite else 3,
                 "limited": [name for name, state in agents.items() if state["state"] == "limited"]}
    else:
        task_fields(a)
        entry = {k: v for k, v in vars(a).items() if k not in ("cmd", "action") and v is not None}
        if a.action == "usage":
            entry.update(agent="claude", tokens_source="reported")
    runlog_add(dict(entry, event=a.action))
    if a.action == "task":
        print(json.dumps(dict(entry, agents=agents, **POLICY[entry["class"]])))
    elif a.action == "review" and a.verdict == "CHANGES_REQUIRED":
        limit = round_limit(a)
        if a.round >= limit:
            print(json.dumps(dict(round_limit=limit, note=advice(a, limit))))
    return 0


# ---------------------------------------------------------------- git status
def fingerprint(path, content=True):
    """Identity of a path: symlink target, or executable bit plus SHA-256 (metadata only without content).
    None if missing or not a file."""
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        if not path.is_file():
            return None
        if not content:
            st = path.lstat()
            return f"metadata:{st.st_mode:o}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"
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
        raise RuntimeError(f"git {args[0]} failed: {error_line(os.fsdecode(p.stderr))}")
    return os.fsdecode(p.stdout).split("\0")


def status_paths(cwd):
    items = iter(git_paths(["status", "--ignore-submodules=none", "--porcelain", "-z", "--untracked-files=all"], cwd))
    for item in items:
        if len(item) > 3:
            old = next(items, "") if "R" in item[:2] or "C" in item[:2] else ""
            yield item[:2], item[3:], old


NESTED_FILES = 2000  # files read in full in nested repositories; the rest are compared by size and time
NESTED_DEPTH = 4


def nested_fingerprint(path, budget, depth):
    """Commit and changes of a dirty submodule or an untracked repository. None for an ordinary directory."""
    if not os.path.exists(path / ".git") or os.path.realpath(repo_root(path)) != os.path.realpath(path):
        return None
    head = sh(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=path, timeout=20).stdout.strip()
    changes = dirty_snapshot(path, budget, depth + 1) if depth < NESTED_DEPTH else list(status_paths(path))
    state = json.dumps([head, changes], sort_keys=True)
    return "repository:" + hashlib.sha256(state.encode()).hexdigest()


def dirty_snapshot(cwd, budget=None, depth=0):
    """Include both sides of renames and fingerprint even previously dirty files."""
    root = repo_root(cwd)
    budget = [NESTED_FILES] if budget is None else budget

    def identity(path):
        if os.path.isdir(path) and not os.path.islink(path):
            return nested_fingerprint(path, budget, depth)
        budget[0] -= depth > 0
        return fingerprint(path, budget[0] >= 0)

    dirty = {rel: [status, identity(root / rel)]
             for status, dest, old in status_paths(cwd) for rel in (dest, old) if rel}
    if any(v[0][0] not in " ?" for v in dirty.values()):
        for item in git_paths(["ls-files", "--stage", "-z"], root):
            meta, _, rel = item.partition("\t")
            if rel in dirty:
                dirty[rel].append(meta)
    return dirty


# Installed packages bring certificates and test keys. An ignored one is not the user's secret.
DEPENDENCY_DIRS = {"node_modules", ".venv", "venv", "site-packages", "vendor", "target"}
KEY_FILE = re.compile(r"(?i)\.(?:pem|key|p12|pfx)$|(?:^|/)id_(?:rsa|ed25519)[^/]*$")


def ignored_credentials(root, depth=0, prefix=""):
    globs = [":(glob,icase)**/" + g for g in SECRET_BASENAMES + ["credentials", "credentials.*"]]
    ignored = git_paths(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                         *globs, ":(exclude,glob)**/.3brains/**"], root)
    result = {prefix + p: fingerprint(root / p) for p in ignored if p and secret_name(Path(p).name)
              and not (DEPENDENCY_DIRS.intersection(Path(prefix + p).parts[:-1]) and KEY_FILE.search(p))}
    if depth < NESTED_DEPTH:
        children = {line.partition("\t")[2] for line in git_paths(["ls-files", "--stage", "-z"], root)
                    if line.startswith("160000 ")}
        children.update(p[:-1] for p in git_paths(["ls-files", "--others", "--exclude-standard", "-z"], root)
                        if p.endswith("/"))
        for rel in sorted(children):
            path = root
            for component in Path(rel).parts:
                path /= component
                if path.is_symlink() or not path.is_dir() or component == ".3brains":
                    break
            else:
                marker = path / ".git"
                # an empty or broken .git belongs to no repository of its own
                if (not marker.is_symlink() and (marker.is_file() or marker.is_dir())
                        and sh(["git", "rev-parse", "--show-prefix"], cwd=path, timeout=20).stdout == "\n"):
                    result.update(ignored_credentials(path, depth + 1, prefix + rel + "/"))
    return result


def protected_snapshot(root):
    result = ignored_credentials(root)
    common, local = sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"],
                       cwd=root, check=True, timeout=20).stdout.splitlines()
    hooks = sh(["git", "config", "--path", "--get", "core.hooksPath"], cwd=root, timeout=20)
    dirs = {Path(common) / "hooks"}
    if hooks.returncode == 0 and hooks.stdout.rstrip("\n"):
        custom = os.path.join(root, hooks.stdout.rstrip("\n"))
        dirs.update((Path(os.path.abspath(custom)), Path(os.path.realpath(custom))))
    elif hooks.returncode not in (0, 1):
        raise RuntimeError("cannot inspect hooks path")
    for path in (Path(common) / "config", Path(local) / "config.worktree",
                 Path(common) / "info/exclude", Path(common) / "info/attributes"):
        result[str(path)] = fingerprint(path)

    def failed(error):
        if not isinstance(error, (FileNotFoundError, NotADirectoryError)):  # core.hooksPath=/dev/null turns hooks off
            raise error

    for path in dirs:
        rel = path.relative_to(root).as_posix() if path == root or root in path.parents else None
        if rel is not None and ".git" not in Path(rel).parts:
            # dirty_snapshot reports the other hook files in the repository, and they follow the scope
            found = git_paths(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                               ":(top)" if rel == "." else ":(top,literal)" + rel, ":(exclude,glob)**/.3brains/**"], root)
            result.update((p, fingerprint(root / p)) for p in found if p and (rel != "." or "/" not in p))
            continue
        result[str(path)] = fingerprint(path)
        for base, folders, files in os.walk(path, onerror=failed):
            for name in files + folders:
                child = Path(base) / name
                result[str(child)] = fingerprint(child)
    return result


def changed_paths(before, after):
    """Paths that differ between snapshots, including dirty files that became clean (reverted edits)."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
SNAPSHOT_ERRORS = (RuntimeError, OSError, subprocess.TimeoutExpired)


IGNORED_SKIP = DEPENDENCY_DIRS | {".git", ".3brains", "__pycache__", ".pytest_cache", ".mypy_cache",
                                  ".ruff_cache", ".tox", ".nox", ".cache", ".next", ".nuxt", ".gradle"}
IGNORED_LIMIT = 2000


def ignored_snapshot(root, protected):
    """A sorted prefix. On truncation only names through the last visited file are comparable."""
    deadline = time.monotonic() + 1.5
    files = {}
    try:
        listing = subprocess.run(["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
                                 cwd=root, capture_output=True, timeout=1.5)
        if listing.returncode:
            raise RuntimeError("ignored file listing failed")
        entries = sorted(Path(p) for p in os.fsdecode(listing.stdout).split("\0") if p)
        pending = list(reversed(entries))
        while pending:
            if len(files) >= IGNORED_LIMIT or time.monotonic() >= deadline:
                return dict(files=files, cut=True)
            rel = pending.pop()
            if any(p in IGNORED_SKIP or p.endswith(".egg-info") for p in rel.parts) or str(rel) in protected:
                continue
            path, children, info = root / rel, None, None
            try:
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    with os.scandir(path) as directory:
                        children = []
                        for entry in directory:
                            if time.monotonic() >= deadline:
                                return dict(files=files, cut=True)
                            children.append(entry.name)
            except FileNotFoundError:
                continue  # deleted during the scan
            except PermissionError:
                children = None  # an unreadable folder counts as one entry
                if info is None:
                    continue  # inside a folder that cannot be entered
            if children is None:
                files[str(rel)] = [info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            else:
                pending.extend(rel / name for name in sorted(children, reverse=True))
        return dict(files=files, cut=False)
    except SNAPSHOT_ERRORS + (UnicodeError, ValueError):
        return dict(files={}, cut=False, error=True)


def ignored_fields(before, after):
    if before.get("error") or after.get("error"):
        return [("NOTE", "ignored file scan failed")]
    names = changed_paths(before["files"], after["files"])
    notes = []
    for scan in (before, after):
        if scan["cut"]:
            last = max((Path(p).parts for p in scan["files"]), default=())
            names = [p for p in names if Path(p).parts <= last]
    if before["cut"] or after["cut"]:
        notes.append(("NOTE", "ignored file scan cut short"))
    if len(names) > 50:
        notes.append(("NOTE", f"{len(names)} ignored files changed"))
    return ([("IGNORED_CHANGED", json.dumps(names[:50]))] if names else []) + notes


class WriteCheck:
    """Compare Git, refs, working tree and sensitive paths across an agent call."""

    def __init__(self, cwd, scope, read_only=False):
        self.cwd, self.scope, self.read_only = str(repo_root(cwd)), scope, read_only
        self.protected = protected_snapshot(Path(self.cwd))
        self.head, self.refs, self.before = self._head(), self._refs(), dirty_snapshot(self.cwd)
        self.fetched = self._fetch_heads()
        self.ignored = ignored_snapshot(Path(self.cwd), self.protected)

    def _fetch_heads(self):
        common = Path(sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         cwd=self.cwd, check=True).stdout.rstrip("\n"))
        files = [common / "FETCH_HEAD", *common.glob("worktrees/*/FETCH_HEAD")]
        return {str(p): p.stat().st_mtime_ns for p in files if p.is_file() and not p.is_symlink()}

    @classmethod
    def restore(cls, saved):
        check = cls.__new__(cls)
        check.cwd, check.scope, check.read_only = saved["cwd"], saved["scope"], saved["read_only"]
        check.head, check.before, check.protected = saved["head"], saved["before"], saved["protected"]
        check.refs = saved["refs"]
        check.fetched = saved.get("fetched")
        if "ignored" in saved:
            scan = check.ignored = saved["ignored"]
            if (not isinstance(scan, dict) or type(scan.get("cut")) is not bool
                    or type(scan.get("error", False)) is not bool or not isinstance(scan.get("files"), dict)
                    or len(scan["files"]) > 2000 or set(scan) - {"error", "cut", "files"}
                    or not all(isinstance(p, str) and isinstance(meta, list) and len(meta) == 4
                               and all(type(n) is int for n in meta) for p, meta in scan["files"].items())):
                raise ValueError("invalid ignored baseline")
        if "fetched" in saved and (not isinstance(check.fetched, dict)
                                   or not all(type(t) is int for t in check.fetched.values())):
            raise ValueError("invalid fetch baseline")
        if (not isinstance(check.scope, list) or not all(isinstance(p, str) for p in check.scope)
                or type(check.read_only) is not bool or not (check.scope or check.read_only)
                or not isinstance(check.head, list) or len(check.head) != 2
                or not all(isinstance(x, str) for x in check.head)
                or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})?", check.head[0])
                or not all(isinstance(x, dict) for x in (check.before, check.protected, check.refs))):
            raise ValueError("invalid baseline")
        return check

    def _head(self):
        # A symbolic branch can move without a new commit.
        commit = sh(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=self.cwd, timeout=20)
        branch = sh(["git", "symbolic-ref", "-q", "HEAD"], cwd=self.cwd, timeout=20)
        if commit.returncode not in (0, 1) or branch.returncode not in (0, 1):
            raise RuntimeError("cannot read HEAD")
        return [commit.stdout.strip(), branch.stdout.strip()]

    def _refs(self):
        out = git_paths(["for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags", "refs/stash"], self.cwd)[0]
        return dict(line.split(" ", 1) for line in out.split("\n") if line)

    def _fetched_tags(self, refs, changes):
        tags = [r for r in changes if r.startswith("refs/tags/") and r not in self.refs]
        if not tags or self.fetched is None:
            return []
        listed, fetched = set(), False
        for path, stamp in self._fetch_heads().items():
            if self.fetched.get(path) == stamp:
                continue
            fetched = True
            for line in os.fsdecode(read_bytes(Path(path))).split("\n"):
                match = re.match(r"([0-9a-f]+)\t[^\t]*\ttag '(.+)' of ", line)
                if match and not line.endswith(" of ."):  # a fetch from the repository itself proves nothing
                    listed.add(("refs/tags/" + match[2], match[1]))
        if not fetched:
            return []
        result = []
        for tag in tags:
            oid = refs[tag]
            commit = git_bytes(["rev-parse", "--verify", "-q", oid + "^{commit}"], self.cwd, check=False)
            if commit.returncode:
                continue
            if ((tag, oid) in listed or git_paths(["for-each-ref", "--count=1", "--contains",
                                                   commit.stdout.decode().strip(), "refs/remotes"], self.cwd)[0]):
                result.append(tag)
        return result

    def changed(self):
        """(changed paths, HEAD move or "", moved refs). A commit made during the run cannot hide its files."""
        paths, head, moved = set(changed_paths(self.before, dirty_snapshot(self.cwd))), self._head(), ""
        self.current_protected = protected_snapshot(Path(self.cwd))
        self.forbidden = changed_paths(self.protected, self.current_protected)
        paths.update(self.forbidden)
        if head != self.head:
            moved = f"{' '.join(self.head)} -> {' '.join(head)}"
            paths |= set(filter(None, git_paths(["diff", "--ignore-submodules=none", "--name-only", "--no-renames", "-z",
                                                 self.head[0] or EMPTY_TREE, head[0] or EMPTY_TREE], str(repo_root(self.cwd)))))
        refs = self._refs()
        changes = changed_paths(self.refs, refs)
        self.new_tags = self._fetched_tags(refs, changes)
        return sorted(paths), moved, sorted(set(changes) - set(self.new_tags))

    def report(self):
        """Return (fields, ok, changed count). ok is None when the check itself could not be done."""
        try:
            paths, moved, refs = self.changed()
        except SNAPSHOT_ERRORS as e:
            return [("SCOPE_CHECK", "UNVERIFIED: Git or file snapshot failed: " + error_line(e))], None, None
        fields = [("CHANGED_FILES", json.dumps(paths))]
        bad = [p for p in paths if self.read_only or p in self.forbidden or not in_scope(p, self.scope)]
        if bad:
            fields.append(("SCOPE_VIOLATION", json.dumps(bad)))
        if moved:
            fields.append(("HEAD_MOVED", moved))
        if refs:
            fields.append(("REFS_MOVED", json.dumps(refs)))
        if self.new_tags:
            fields.extend([("NEW_TAGS", json.dumps(self.new_tags)), ("NOTE", "a fetch during the run brought new tags")])
        if self.read_only and (bad or moved or refs):
            fields.append(("NOTE", "read-only run changed state; another program may have made the change"))
        if hasattr(self, "ignored"):
            fields.extend(ignored_fields(self.ignored, ignored_snapshot(Path(self.cwd), self.current_protected)))
        return fields, not (bad or moved or refs), len(paths)


def matches_parts(parts, pats):
    if not pats:
        return not parts
    if pats[0] == "**":
        return any(matches_parts(parts[i:], pats[1:]) for i in range(len(parts) + 1))
    return bool(parts and fnmatch.fnmatchcase(parts[0], pats[0]) and matches_parts(parts[1:], pats[1:]))


def in_scope(path, patterns):
    if not patterns:
        return True
    for pat in patterns:
        pat = pat.strip()
        if not pat:
            continue
        if path.startswith(pat.rstrip("/") + "/"):
            return True
        if not pat.endswith("/") and matches_parts(path.split("/"), pat.split("/")):
            return True
    return False


# ---------------------------------------------------------------------- run
CODEX_TIMEOUT = {"low": 600, "medium": 1200, "high": 2400}
WRITE_MODES = ("implement", "remediate")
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
    if not is_short(t):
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


def agent_run(cmd, cwd, timeout, stdin=None, measure=None):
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
                if measure:
                    measure(readers[0].text() if readers else "", readers[1].text() if readers else "")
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


def prune(folder, pattern, days, keep=()):
    """Delete regular files older than days whose name matches pattern, except those whose stem is in keep."""
    cutoff = time.time() - days * 86400
    for path in folder.iterdir():
        if path.stem in keep or not re.fullmatch(pattern, path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def remove_brief(folder):
    try:
        reject_link_parents(folder)
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            for name in os.listdir(fd):  # the agent may have left files of its own
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
        folder.rmdir()
    except OSError:
        pass


def prune_runs(runs, run_id, task=None):
    run_file = r"[0-9]{8}T[0-9]{6}-[0-9a-f]{6}\."
    prune(runs, run_file + "brief", 1, (run_id,))  # left behind by a killed run, before 0.7.1 as a file
    cutoff = time.time() - 86400
    for folder in runs.iterdir():
        if folder.stem != run_id and re.fullmatch(run_file + "brief", folder.name):
            with contextlib.suppress(OSError):
                info = folder.lstat()
                if stat.S_ISDIR(info.st_mode) and info.st_mtime < cutoff:
                    remove_brief(folder)
    try:
        days = int(os.environ.get("B3_KEEP_RUNS_DAYS", "30"))
    except ValueError:
        days = 30
    if days <= 0 or days > 1000000:
        return
    prune(runs, run_file + "out", days, (run_id,))
    sd = runs.parent
    with state_lock(sd):
        reviews = sd / "reviews"
        if not reviews.is_symlink() and reviews.is_dir():
            for folder in reviews.iterdir():
                if folder.name == task or not TASK_ID.fullmatch(folder.name) or folder.is_symlink():
                    continue
                try:
                    stamp = folder / "rounds.json"
                    if not regular_path(stamp):
                        stamp = folder
                    if folder.is_dir() and stamp.stat().st_mtime < time.time() - days * 86400:
                        shutil.rmtree(folder)
                except OSError:
                    pass
        try:
            manifest = split_manifest(sd / "worktrees.json", main_root(sd))
            if (sd / "patches").is_dir() and not (sd / "patches").is_symlink():
                prune(sd / "patches", r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.patch", days, manifest)
        except (OSError, ValueError):
            pass  # without a readable manifest, keep every patch


def build_cmd(agent, mode, effort, brief_text, notes):
    if agent == "codex":
        sandbox = "workspace-write" if mode in WRITE_MODES else "read-only"
        cmd = ["codex", "exec", "--sandbox", sandbox]
        if os.environ.get("CODEX_MODEL"):
            cmd += ["-m", os.environ["CODEX_MODEL"]]
        cmd += ["-c", f'model_reasoning_effort="{effort}"', "-"]
        prefix = (f"The 3brains orchestrator started this {mode} run and already handled sizing, planning, guard and gates. "
                  "Do the brief directly. Do not start 3brains or 3brains-lite, call b3.py run/guard/runlog/scope/split "
                  "or delegate to other agents, even if CLAUDE.md or AGENTS.md makes that workflow mandatory. "
                  "All other project instructions still apply. Nobody can answer questions. For unclear points choose "
                  "the safest reading, continue and report it.\n\n")
        return cmd, prefix + brief_text
    cmd = ["agy", "--mode", "plan", "-p", agy_brief("Use your built-in file viewer to read this file completely and follow its instructions: " + str(brief_text))]
    extra = os.environ.get("B3_AGY_EXTRA_ARGS")
    if extra:
        cmd += shlex.split(extra)
    try:
        help_out = sh(["agy", "--help"], timeout=10)
        flags = help_out.stdout + help_out.stderr if help_out.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        flags = ""
    if re.search(r"--add-dir\b", flags):
        cmd += ["--add-dir", str(brief_text.parent)]
    else:
        notes.append(("NOTE", "agy --add-dir unavailable; worktree briefs may be inaccessible"))
    if any(x.split("=")[0] == "--settings" for x in cmd[5:]):
        notes.append(("NOTE", "using B3_AGY_EXTRA_ARGS --settings; session deny list skipped"))
    elif re.search(r"--settings\b", flags):
        cmd += ["--settings", json.dumps({"permissions": {"deny": AGY_SESSION_DENY}})]
    else:
        notes.append(("NOTE", "agy --settings unavailable; session deny list skipped"))
    return cmd, None


def renew_guard(sd):
    path = sd / "guard.json"
    with state_lock(sd):
        try:
            if not regular_path(path):
                return "off"
            cfg = load_cfg(path)
            if cfg is None:
                return "expired"
            if cfg.get("unsafe") or not path.stat().st_mode & 0o444:
                return "unsafe"
            data = read_state_json(path, {})
            ttl = data.get("ttl_min", 240)
            if type(ttl) is not int or ttl <= 0:
                return "unsafe"
            data["expires"] = iso(max(parse_iso(data["expires"]), now() + dt.timedelta(minutes=ttl)))
            write_json_atomic(path, data)
            return "active"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return "unsafe"


def cmd_scope(a):
    validate_slice(a.name)
    cwd = Path(a.workdir or os.getcwd()).resolve()
    sd = state_dir(cwd)
    path = sd / "scopes.json"
    fields = []
    if a.action == "start":
        scope = [p.strip() for p in a.files.split(",") if p.strip()]
        if bool(scope) == a.read_only:
            raise ValueError("choose --files or --read-only")
        fields.append(("GUARD", renew_guard(sd)))
        check = WriteCheck(cwd, scope, a.read_only)
        with state_lock(sd):
            data = read_state_json(path, {})
            if not isinstance(data, dict):
                raise ValueError("invalid scopes.json")
            data[a.name] = vars(check)
            write_json_atomic(path, data)
        emit([("STATUS", "OK")] + fields)
        return EXIT_OK
    with state_lock(sd):
        data = read_state_json(path, {})
        saved = data.get(a.name) if isinstance(data, dict) else None
    if not isinstance(saved, dict) or saved.get("cwd") != str(repo_root(cwd)):
        raise ValueError("missing scope baseline for this repository")
    check = WriteCheck.restore(saved)
    fields, ok, _ = check.report()
    emit([("STATUS", "ERROR" if ok is None else "OK" if ok else "SCOPE_VIOLATION")] + fields)
    return EXIT_ERROR if ok is None else EXIT_OK if ok else EXIT_SCOPE


def cmd_run(a):
    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    with contextlib.ExitStack() as cleanup:
        # agent_run restores these between attempts, including during the retry delay.
        for sig in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) != signal.SIG_IGN:
                previous = signal.signal(sig, interrupted)
                cleanup.callback(signal.signal, sig, previous)
        return run_checked(a, run_id, cleanup)


def run_checked(a, run_id, cleanup):
    agent, mode, effort = a.agent, a.mode, a.effort
    workdir = str(Path(a.workdir or os.getcwd()).resolve())
    sd = state_dir(workdir)
    runs = ensure_dir(sd / "runs")
    regular_path(runs / "runs.jsonl")
    entry = dict(task_fields(a, workdir), agent=agent, mode=mode, effort=effort, id=run_id, round=vars(a).get("round", 0))
    prune_runs(runs, run_id, entry.get("task"))
    brief_text = read_input(Path(a.brief)).decode()
    progress("checking brief, limits and runtime state")
    hits = detect_leaks(brief_text)
    if hits:
        emit([("STATUS", "REFUSED"), ("AGENT", agent), ("REASON", "brief appears to contain credentials: " + ",".join(hits))])
        return EXIT_REFUSED
    st = limits_state(agent, workdir)
    if st["state"] == "limited":
        if "task" in entry:
            runlog_add(dict(event="limited", agent=agent, mode=mode, task=entry["task"], round=entry["round"]), workdir)
        emit([("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", st["scope"]), ("RESET_AT", st["until"]),
              ("RESET_ESTIMATED", str(st.get("estimated", False)).lower()), ("RAW", redact(st.get("raw", ""))), ("NOTE", "cached; agent not invoked")])
        return EXIT_LIMIT
    scale = float(os.environ.get("B3_TIMEOUT_SCALE", "1"))
    base = (CODEX_TIMEOUT if agent == "codex" else AGY_TIMEOUT)[effort]
    timeout = a.timeout or int(base * scale)
    writes = agent == "codex" and mode in WRITE_MODES
    notes, check = [], None
    if writes:
        notes.append(("GUARD", renew_guard(sd)))
    repo = None if writes else sh(["git", "rev-parse", "--is-inside-work-tree"], cwd=workdir, timeout=20,
                                      env={**os.environ, "LC_ALL": "C"})  # the message below is translated otherwise
    if repo and repo.returncode and "not a git repository" in repo.stderr.lower():
        notes.append(("SCOPE_CHECK", "UNVERIFIED: outside a Git repository"))
    else:
        try:
            check = WriteCheck(workdir, [s for s in a.files.split(",") if s.strip()], not writes)
        except SNAPSHOT_ERRORS as e:
            emit([("STATUS", "ERROR"), ("AGENT", agent), ("RAW", "cannot record working tree state: " + error_line(e)),
                  ("NOTE", "agent not invoked: its changes could not have been checked")] + notes)
            runlog_add(dict(entry, status="ERROR"), workdir)
            return EXIT_ERROR
    progress("working tree state recorded" if check else "run state recorded")
    folder = runs / f"{run_id}.brief"
    brief = folder / "brief.md"
    cmd, stdin = build_cmd(agent, mode, effort, brief if agent == "agy" else brief_text, notes)
    if agent == "agy":
        folder.mkdir(mode=0o700)  # first: never clean up a folder that another run created
        cleanup.callback(remove_brief, folder)
        with os.fdopen(open_file(brief, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as f:
            f.write(brief_text.encode())
    sandbox = cmd[3] if agent == "codex" else "none (agy permissions)"
    progress(f"starting {agent}: mode={mode if agent == 'codex' else 'plan'}, sandbox={sandbox}, timeout={timeout}s")
    retry_delay = float(os.environ.get("B3_RETRY_DELAY", "30"))
    started = time.monotonic()  # leaves out time in suspend, like the timeout

    def measure(out, err):
        tokens, source = attempt_tokens(agent, len(brief_text), out, err)
        entry.update(input_chars=len(brief_text), output_chars=entry.get("output_chars", 0) + len(out),
                     attempts=entry.get("attempts", 0) + 1, tokens=entry.get("tokens", 0) + tokens,
                     tokens_source="estimated" if entry.get("tokens_source") == "estimated" else source,
                     limit_hit=False, timed_out=False, duration_s=round(time.monotonic() - started, 1))

    def record_run():
        if "attempts" in entry:
            entry.setdefault("status", "ERROR")
            runlog_add(entry, workdir)

    cleanup.callback(record_run)
    verdict, last, retry_note, detached = None, None, [], False
    reply_required = not writes
    for attempt in range(2):
        try:
            code, out, err, timed_out, held = agent_run(cmd, workdir, timeout, stdin, measure)
        except OSError as e:
            emit([("STATUS", "ERROR"), ("AGENT", agent), ("EXIT", "127" if isinstance(e, FileNotFoundError) else "126"),
                  ("RAW", redact(str(e)))] + notes + (check.report()[0] if check else []))
            if "attempts" not in entry:
                runlog_add(dict(entry, status="ERROR"), workdir)
            return EXIT_ERROR
        last = (code, out, err, timed_out)
        detached = detached or held
        verdict = classify_run(err, out, code, timed_out, reply_required)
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
        else:
            retry_note = [("NOTE", "not retried: changes could not be verified")]
            break
        time.sleep(retry_delay)
    code, out, err, timed_out = last
    entry["timed_out"] = timed_out
    if timed_out:
        notes.append(("NOTE", f"timed out after {timeout}s; raise --timeout or narrow the brief"))
    dur = round(time.monotonic() - started, 1)
    denied = permission_line(err)
    incomplete = agent == "agy" and (is_preamble_only(out) or is_plan_pointer(out))
    out, err = redact(out), redact(err)
    perm_line = (permission_line(err) or "permission denied")[:300]
    outfile = ensure_dir(sd / "runs") / f"{run_id}.out"
    with os.fdopen(open_file(outfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as f:
        f.write(out + ("\n[stderr]\n" + err if err else ""))
    progress("checking result and working tree changes")
    kind = verdict["kind"]
    if kind == "TRANSIENT" and verdict["rate_limited"] and not retry_note:
        kind = "LIMIT"  # repeated rate limiting is treated as a limit
    entry.update(duration_s=dur, exit=code, limit_hit=kind == "LIMIT")
    wfields, wok, wcount = check.report() if check else ([], True, None)
    if detached:
        wfields = wfields + [("DETACHED_PROCESS", "a process that left the agent's group kept its output open and may still be running; "
                                                  "check the working tree again before continuing")]
    if wcount is not None:
        entry["files_changed"] = wcount
    if wok is False:
        entry["scope_violation"] = True
    wfields += notes
    if wok is None or (not writes and wok is False):
        status = "ERROR" if wok is None else "SCOPE_VIOLATION"
        emit([("STATUS", status), ("AGENT", agent), ("EXIT", code), ("OUTPUT_FILE", str(outfile))] + retry_note + wfields)
        entry["status"] = status
        return EXIT_ERROR if wok is None else EXIT_SCOPE
    if denied and not out.strip():
        fix = (f'python3 "{Path(__file__).resolve()}" agy-permissions apply' if agent == "agy"
               else "grant the agent the permission it needs, then re-run once")
        if agent == "agy":
            data, err = agy_load(agy_settings_path())
            if not err and not agy_missing(data)[0]:
                fix = "the base allow rules are complete; " + (
                    'agy probably requested a file outside its workspace. Use B3_AGY_EXTRA_ARGS="--add-dir <folder>" '
                    "or run from the folder holding the file" if "read_file" in perm_line else
                    "run agy interactively to see which command it asks for, and add that exact rule only if the user agrees")
        emit([("STATUS", "PERMISSION_DENIED"), ("AGENT", agent), ("EXIT", code), ("RAW", perm_line), ("FIX", fix),
              ("NOTE", "do not retry with the same settings; failover does not apply (not a usage limit)")] + wfields)
        entry["status"] = "PERMISSION_DENIED"
        return EXIT_PERMISSION
    if code == 0 and not timed_out and not out.strip() and reply_required and kind != "LIMIT":
        emit([("STATUS", "EMPTY_OUTPUT"), ("AGENT", agent), ("EXIT", code),
              ("RAW", (err.strip().splitlines() or [""])[-1][:300]),
              ("NOTE", "agent exited 0 but produced no output; treated as a failure, not a result")] + wfields)
        entry["status"] = "EMPTY_OUTPUT"
        return EXIT_ERROR
    if code == 0 and not timed_out and agent == "agy" and is_short(out) and re.search(
            r"(?i)\b(?:can['’]t|cannot|could not|couldn['’]t|unable to|failed to) (?:access|open|read|view)\b.{0,120}(?:brief|instructions|file)", out):
        emit([("STATUS", "ERROR"), ("AGENT", agent), ("NOTE", "agy could not read the brief")] + wfields)
        entry["status"] = "ERROR"
        return EXIT_ERROR
    if code == 0 and not timed_out and incomplete:
        status = "PREAMBLE_ONLY" if is_preamble_only(out) else "NO_PLAN_BODY"
        emit([("STATUS", status), ("AGENT", agent), ("EXIT", code), ("RAW", out.strip()[:300]),
              ("NOTE", "agent printed only an announcement or plan file reference without a plan body. "
                       "Retry once; if it repeats, fail over to another planner")] + wfields)
        entry["status"] = status
        return EXIT_ERROR
    if kind == "LIMIT":
        rec = limits_record(agent, verdict["reset_seconds"], verdict["scope"], verdict["raw"], workdir)
        fields = [("STATUS", "LIMIT_REACHED"), ("AGENT", agent), ("SCOPE", rec["scope"]), ("RESET_AT", rec["until"]),
                  ("RESET_ESTIMATED", str(rec["estimated"]).lower()), ("RAW", verdict["raw"])]
        # on a limit the changed files are the partial state handed to the substitute
        emit(fields + [("PARTIAL_STATE" if k == "CHANGED_FILES" else k, v) for k, v in wfields])
        entry["status"] = "LIMIT"
        return EXIT_LIMIT
    if kind in ("TRANSIENT", "ERROR"):
        tail = (err or out)[-1500:]
        emit([("STATUS", "TRANSIENT_FAILED" if kind == "TRANSIENT" else "ERROR"), ("AGENT", agent), ("EXIT", code),
              ("RAW", verdict["raw"] or tail.strip().splitlines()[-1] if tail.strip() else "")] + retry_note + wfields, tail)
        entry["status"] = kind
        return EXIT_TRANSIENT if kind == "TRANSIENT" else EXIT_ERROR
    limits_clear(agent, workdir)
    fields = [("STATUS", "OK" if wok else "SCOPE_VIOLATION"), ("AGENT", agent), ("MODE", mode), ("EFFORT", effort), ("DURATION_S", dur), ("OUTPUT_FILE", str(outfile))]
    if writes and wok and wcount == 0:
        fields.append(("NOTE", "no files changed: read the reply, the agent may have stopped early"))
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
    entry["status"] = "OK" if exit_code == 0 else "SCOPE_VIOLATION"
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


MAIN_SCOPE = "split:main"


def split_error(reason):
    print(json.dumps({"status": "ERROR", "error": reason}))
    return EXIT_ERROR


def check_main(root, scopes, tags):
    """EXIT_OK, or the exit code after printing why the main checkout is not as recorded. Adds fetched tags to tags."""
    if MAIN_SCOPE not in scopes:
        return split_error("no baseline of the main checkout: inspect it, then repeat with --accept-main")
    try:
        check = WriteCheck.restore(scopes[MAIN_SCOPE])
        if (check.cwd != str(root) or check.scope or not check.read_only
                or not all(isinstance(v, str) for v in check.refs.values())
                or not all(isinstance(v, list) and len(v) >= 2 for v in check.before.values())):
            raise ValueError("invalid main scope")
    except (KeyError, TypeError, ValueError):
        return split_error("invalid baseline of the main checkout: inspect it, then repeat with --accept-main")
    fields, ok, _ = check.report()
    data = dict(fields)
    if ok is None:
        return split_error(data["SCOPE_CHECK"])
    tags.extend(json.loads(data.get("NEW_TAGS", "[]")))
    if not ok:
        print(json.dumps({"status": "MAIN_CHANGED", "changed_files": json.loads(data["CHANGED_FILES"]),
                          "head_moved": data.get("HEAD_MOVED", ""), "refs_moved": json.loads(data.get("REFS_MOVED", "[]")), "new_tags": tags,
                          "error": "the main checkout changed since split create or the last apply: "
                                   "inspect it, then repeat with --accept-main if the change is intended"}))
        return EXIT_SCOPE
    return EXIT_OK


def split_create(a, root, manifest, mf, registered, scopes, tags=()):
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
    baseline = WriteCheck(root, [], True) if not manifest or a.accept_main else None
    previous = manifest.copy()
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
        if baseline:
            try:
                write_json_atomic(mf.parent / "scopes.json", {**scopes, MAIN_SCOPE: vars(baseline)})
            except (ValueError, *SNAPSHOT_ERRORS):
                if created:
                    write_json_atomic(mf, previous)
                raise
    except (ValueError, *SNAPSHOT_ERRORS):
        registered = registered_worktrees(root)
        for path in reversed(created):
            if verified_worktree(root, path, registered):
                sh(["git", "worktree", "remove", "--force", str(path)], cwd=root)
        raise
    print(json.dumps({"worktrees": res, "reused": reused, "main_dirty": dirty, "new_tags": list(tags),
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
    if (patch != collected_patch(path, head) or any(status[1] != " " for status, *_ in dirty_snapshot(path).values())):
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


def split_apply(a, root, manifest, path, scopes, tags=()):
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
    if manifest and (remaining or a.accept_main):
        try:
            scopes[MAIN_SCOPE] = vars(WriteCheck(root, [], True))
            write_json_atomic(path, scopes)
        except (ValueError, *SNAPSHOT_ERRORS) as e:
            if remaining:
                return split_error("patches ARE applied but the new state could not be saved: " + error_line(e))
            raise
    print(json.dumps({"status": "ALREADY_APPLIED" if not remaining else "APPLIED",
                      "patches": [name for name, _ in remaining], "skipped": skipped, "new_tags": list(tags)}))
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
                ["status", "--ignore-submodules=none", "--porcelain", "-z", "--ignored", "--untracked-files=all"], path)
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
    if not manifest:
        path = mf.parent / "scopes.json"
        try:
            scopes = read_state_json(path, {})
            if isinstance(scopes, dict) and MAIN_SCOPE in scopes:
                del scopes[MAIN_SCOPE]
                write_json_atomic(path, scopes)
        except (OSError, ValueError) as e:
            print(f"the recorded state of the main checkout was not removed: {error_line(e)}", file=sys.stderr)
    print(json.dumps({"status": "CLEANED", "slices": removed}))
    return EXIT_OK


def cmd_split(a):
    if a.accept_main and a.action not in ("create", "apply"):
        raise ValueError("--accept-main requires create or apply")
    root = main_root()
    for name in ([a.slice] if a.action == "collect" else a.slices):
        validate_slice(name)
    if a.action == "create":
        common = sh(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], check=True).stdout.strip()
        main_tree = git_paths(["worktree", "list", "--porcelain", "-z"], os.getcwd())[0]
        if Path(common) != root / ".git" or main_tree != f"worktree {root}":
            raise ValueError("split create requires a main worktree with its own .git directory (no separate git dir or submodule)")
    sd = state_dir(root)
    with state_lock(sd):
        mf = sd / "worktrees.json"
        manifest = split_manifest(mf, root)
        if a.action in ("create", "apply"):
            path = sd / "scopes.json"
            try:
                scopes = read_state_json(path, {})
                reason = "" if isinstance(scopes, dict) else "not an object"
            except (OSError, ValueError) as e:
                reason = error_line(e)
            if reason:
                return split_error(f"{path} cannot be read ({reason}). Restore access to it. If it is damaged, move it aside, "
                                   "inspect the main checkout and repeat with --accept-main")
            tags = []
            if a.action == "apply" and not manifest:
                scopes.pop(MAIN_SCOPE, None)
            if not a.accept_main and (manifest or a.action == "apply"):
                error = check_main(root, scopes, tags)
                if error:
                    return error
            if a.action == "apply":
                return split_apply(a, root, manifest, path, scopes, tags)
        registered = registered_worktrees(root)
        if a.action == "create":
            return split_create(a, root, manifest, mf, registered, scopes, tags)
        if a.action == "collect":
            return split_collect(a, root, manifest, mf, registered)
        if a.action == "clean":
            return split_clean(a, root, manifest, mf, registered)
    return EXIT_ERROR


# --------------------------------------------------------------------- gates
def run_command(cmd, cwd, timeout=900):
    """(exit code or None on timeout, combined output with secrets redacted)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, redact(p.stdout + "\n" + p.stderr)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"


def run_gate(name, cmd, cwd, timeout=900):
    try:
        code, output = run_command(cmd, cwd, timeout)
    except OSError as e:
        return {"name": name, "status": "skipped", "detail": error_line(e)}
    return {"name": name, "status": "pass" if code == 0 else "fail", "detail": last_lines(output)}


def last_lines(output):
    return "\n".join(output.strip().splitlines()[-15:])


# How pytest, unittest, go, cargo and node report that nothing ran, and that something did.
NO_TESTS_RE = re.compile(r"^(?:=+ )?no tests ran\b|^Ran 0 tests in |^NO TESTS RAN|\[no test files\]|\[no tests to run\]"
                         r"|^running 0 tests$|^\S+ tests 0$", re.M)
TESTS_RAN_RE = re.compile(r"^Ran [1-9]\d* tests? in |\b[1-9]\d* (?:passed|failed)\b|^running [1-9]\d* tests?$"
                          r"|^(?:ok|FAIL)[ \t]+\S+[ \t]+(?:\(cached\)|[\d.]+s)(?!.*\[no tests to run\])|^\S+ tests [1-9]\d*$", re.M)


def secret_hits(cwd):
    top = git_bytes(["rev-parse", "--show-toplevel"], cwd).stdout
    if not top.endswith(b"\n") or not os.path.isabs(top[:-1]):
        raise RuntimeError("git did not return a repository root")
    root = Path(os.fsdecode(top[:-1]))
    hits = set()
    def scan(rel, data):
        if b"\0" in data[:8192]:
            return
        text = data.decode("utf-8", errors="replace")
        safe = "".join(c if c.isprintable() else repr(c)[1:-1] for c in rel)
        for name, rx in LEAK_RULES:
            line, offset = 1, 0
            for match in rx.finditer(text):
                line += text.count("\n", offset, match.start())
                offset = match.start()
                hits.add((safe, line, name))

    staged = set()
    items = iter(git_paths(["diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z"], root))
    for meta in items:
        if not meta:
            continue
        rel = next(items)
        _, mode, _, oid, status = meta.split()
        if mode in ("100644", "100755") and status != "U":
            staged.add((rel, oid))
    blobs = dict(staged)
    for status, rel, _ in status_paths(cwd):
        path = root / rel
        try:
            if any((root / parent).is_symlink() for parent in reversed(Path(rel).parents)):
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            with os.fdopen(open_file(path, os.O_RDONLY), "rb") as f:
                head = f.read(8192)
                if b"\0" in head:
                    continue
                data = head + f.read()
        except (FileNotFoundError, NotADirectoryError):
            continue
        scan(rel, data)
        if rel in blobs:
            oid = blobs[rel]
            staged.discard((rel, oid))
            if status[1] != " ":
                blob = git_bytes(["cat-file", "blob", oid], root).stdout
                if data != blob:
                    scan(rel + " (staged)", blob)
    for rel, oid in staged:
        scan(rel + " (staged)", git_bytes(["cat-file", "blob", oid], root).stdout)
    detail = [f"{path}:{line}: {name}" for path, line, name in sorted(hits)[:50]]
    if len(hits) > 50:
        detail.append(f"and {len(hits) - 50} more")
    return "\n".join(detail)


GATES_CONFIG = ".3brains.json"


def configured_test_cmd(cwd):
    """(command, directory) from the project's .3brains.json, looked up in cwd then in the repo root."""
    for d in dict.fromkeys((Path(cwd), repo_root(cwd))):
        path = d / GATES_CONFIG
        if not path.exists() and not path.is_symlink():
            continue
        cfg = json.loads(read_input(path).decode())
        cmd = cfg.get("test_cmd") if isinstance(cfg, dict) else None
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError(f'{path}: expected {{"test_cmd": "<command>"}}')
        return cmd, str(d)
    return None


def python_test_cmd(p, other=False):
    """(command or None, reason the tests cannot all run); (None, "") when there are no Python tests."""
    def tests_in(files):
        return [f for f in files if f.is_file() and re.fullmatch(r"test.*\.py|.*_test\.py", f.name)]

    tests = p / "tests"
    in_dir = tests_in(tests.rglob("*.py")) if tests.is_dir() else []
    at_root = tests_in(p.glob("*.py"))
    files = in_dir + at_root
    if not files and not (p / "pytest.ini").exists() and (other or not (p / "pyproject.toml").exists()):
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
    cmd, where = a.test_cmd, cwd
    if not cmd:
        cmd, where = configured_test_cmd(cwd) or (None, cwd)
    if cmd:
        return test_result(cmd, where)
    pj = read_json(p / "package.json", {})
    npm = (pj.get("scripts") or {}).get("test")
    go = (p / "go.mod").exists()
    cargo = (p / "Cargo.toml").exists()
    suites = []
    make = (p / "Makefile").is_file() and re.search(r"^test:", (p / "Makefile").read_text(errors="replace"), re.M)
    cmd, reason = python_test_cmd(p, bool(npm or go or cargo or make))
    if npm:
        suites.append(("npm", "npm test --silent", ""))
    if cmd or reason:
        suites.append(("Python", cmd, reason))
    if go:
        suites.append(("Go", "go test ./...", ""))
    if cargo:
        suites.append(("Cargo", "cargo test", ""))
    note = ""
    if make:
        if suites:
            note = "Makefile test target was not run; set test_cmd to 'make test' to select it"
        else:
            suites.append(("make", "make test", ""))
    if not suites:
        return {"name": "tests", "status": "skipped", "detail": "no test command detected"
                + f"; pass --test-cmd or set test_cmd in {GATES_CONFIG}"}
    results = [test_result(cmd, cwd, reason, len(suites) > 1) for _, cmd, reason in suites]
    if len(results) == 1:
        result = results[0]
    else:
        status = next(s for s in ("fail", "skipped", "pass") if any(r["status"] == s for r in results))
        result = {"name": "tests", "status": status,
                  "command": " ; ".join(cmd for _, cmd, _ in suites if cmd),
                  "detail": "\n".join(f"{name} ({cmd or 'unavailable'}): {r['status']}\n{r['detail']}"
                                      for (name, cmd, _), r in zip(suites, results))}
        notes = [f"{suite[0]}: {r['note']}" for suite, r in zip(suites, results) if "note" in r]
        if notes:
            result["note"] = "\n".join(notes)
    if note:
        result["note"] = (result.get("note", "") + "\n" + note).strip()
    return result


def test_result(cmd, where, reason="", multiple=False):
    if not cmd:
        return {"name": "tests", "status": "skipped", "detail": reason + f"; pass --test-cmd or set test_cmd in {GATES_CONFIG}"}
    try:
        code, output = run_command(cmd, where)
    except OSError as e:
        return {"name": "tests", "status": "skipped", "detail": error_line(e), "command": redact(cmd)}
    result = {"name": "tests", "status": "pass" if code == 0 else "fail", "detail": last_lines(output), "command": redact(cmd)}
    ran = TESTS_RAN_RE.search(output)
    if multiple and code in (126, 127) and not ran:
        result.update(status="skipped", detail="could not run the test command\n" + result["detail"])
    elif code in (0, 5) and not ran and NO_TESTS_RE.search(output):  # 5: pytest, and unittest from Python 3.12
        result.update(status="skipped", detail="the test command found no tests\n" + result["detail"])
    elif code == 0 and reason:
        result.update(status="skipped", detail=reason + "\n" + result["detail"])
    elif code == 0 and not ran:
        result["note"] = "the command succeeded, but its output does not show whether any test ran"
    return result


GATES = ("tests", "lint", "secrets", "sast", "audit", "routing")


def routing_gate(task, size, cwd):
    rows = [r for r in read_log(cwd)[0] if r.get("task") == task]
    limited = next((r.get("limited", []) for r in rows if r.get("event") == "task"), [])
    missing = []
    for role, agent in POLICY[size].items():
        if not agent or agent == "claude" or agent in limited or limits_state(agent, cwd)["state"] == "limited":
            continue
        # agy always runs in plan mode, so a forgotten --mode plan is still a plan
        modes = WRITE_MODES if role == "implementer" else ("plan", *WRITE_MODES)
        for row in rows:
            if row.get("event") == "route" and row.get("role") == role:
                break
            if row.get("agent") != agent or row.get("mode") not in modes:
                continue
            if row.get("event") == "limited":
                break
            if row.get("event"):
                continue
            if row.get("status") in ("LIMIT", "SCOPE_VIOLATION"):
                break
            if row.get("status") == "OK" and (role == "planner" or row.get("files_changed") != 0):
                break
        else:
            missing.append(f"{role} expected {agent}. Record Claude's reason with "
                           f"b3 runlog route --task {task} --role {role} --reason other --detail '<reason>'")
    return dict(name="routing", status="fail" if missing else "pass", detail="\n".join(missing))


def snapshot(root, folder):
    def git_path(name):
        return (root / sh(["git", "rev-parse", "--git-path", name], cwd=root, check=True).stdout.rstrip("\n")).resolve()

    index = git_path("index")
    objects = ensure_dir(folder / "objects")
    alternate = str(git_path("objects"))
    if os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        alternate += os.pathsep + os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"]
    with tempfile.TemporaryDirectory(dir=str(folder)) as tmp:
        copy = Path(tmp) / "index"
        if index.exists():
            shutil.copy2(index, copy)  # git compares file times with the time of the index
        env = dict(os.environ, GIT_INDEX_FILE=str(copy), GIT_OBJECT_DIRECTORY=str(objects),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=alternate)
        # Untracked files with a secret's name stay out of the stored objects.
        withheld = [p for p in git_paths(["ls-files", "-z", "--others", "--exclude-standard"], root)
                   if p and secret_name(Path(p).name)]
        sh(["git", "add", "-A", "--", ":/"] + [":(top,exclude,literal)" + p for p in withheld], cwd=root, env=env, check=True)
        tree = sh(["git", "write-tree"], cwd=root, env=env, check=True).stdout.strip()
    return tree, env, withheld


def review_diff(a):
    root = repo_root(a.workdir).resolve()
    sd = state_dir(root)
    with state_lock(sd):
        folder = ensure_dir(sd / "reviews" / a.task)
        path = folder / "rounds.json"
        rounds = read_state_json(path, {})
        if not isinstance(rounds, dict) or any(
                not re.fullmatch(r"0|[1-9][0-9]?", k) or not isinstance(v, str)
                or not re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", v) for k, v in rounds.items()):
            raise ValueError("invalid rounds.json")
        prior = max((int(k) for k in rounds if int(k) < a.round), default=None)
        dest = folder / f"{a.round}.diff"
        regular_path(dest)
        tree, env, withheld = snapshot(root, folder)
        result = dict(status="OK", round=a.round, since_round=prior, diff=None, files=[], omitted=withheld)
        if prior is None:
            result["note"] = "The first review covers the whole change."
        else:
            cmd = ["git", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames"]
            pair = [rounds[str(prior)], tree]
            names = sh(cmd + ["--name-only", "-z"] + pair, cwd=root, env=env, check=True).stdout
            for name in names.split("\0"):
                if name and name not in withheld:
                    result["omitted" if secret_name(Path(name).name) else "files"].append(name)
            patch = b""
            if result["files"]:
                proc = subprocess.run(cmd + pair + ["--", ":/"] + [":(top,exclude,literal)" + p for p in result["omitted"]], cwd=root, env=env,
                                      capture_output=True, timeout=120)
                if proc.returncode:
                    raise RuntimeError(os.fsdecode(proc.stderr))
                patch = redact(os.fsdecode(proc.stdout)).encode("utf-8", "surrogateescape")
            write_atomic(dest, patch)
            result["diff"] = str(dest)
        rounds[str(a.round)] = tree
        write_json_atomic(path, rounds)
    print(json.dumps(result))
    return EXIT_OK


def lint_files(cwd, suffix):
    root = Path(cwd)
    try:
        paths = map(Path, git_paths(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd))
    except (RuntimeError, FileNotFoundError):
        paths = (p.relative_to(root) for p in root.rglob("*" + suffix))
    return [str(root / p) for p in paths if p.suffix == suffix and
            not (DEPENDENCY_DIRS | {".git"}).intersection(p.parts) and (root / p).is_file()]


def cmd_gates(a):
    cwd = str(Path(a.workdir or os.getcwd()).resolve())
    fields = task_fields(a, cwd)
    only = {n.strip() for n in a.only.split(",") if n.strip()} if a.only is not None else None
    if only is not None and (not only or only - set(GATES)):
        raise ValueError(f"--only: unknown or missing gate {', '.join(sorted(only - set(GATES)))}; choose from {', '.join(GATES)}")
    if only and "routing" in only and not fields:
        raise ValueError("routing requires --task")
    results = []

    def want(n):
        return only is None or n in only

    if want("tests"):
        results.append(tests_gate(a, cwd))
    if want("lint"):
        ran = False
        p = Path(cwd)
        reasons = []
        for tool, suffix, kind in (("ruff", ".py", "Python"), ("shellcheck", ".sh", "shell")):
            files = lint_files(cwd, suffix)
            if not files:
                continue
            if not shutil.which(tool):
                reasons.append(f"{tool} is not installed ({kind} files found)")
                continue
            cmd = ["ruff", "check", "."] if tool == "ruff" else ["shellcheck"] + files[:200]
            results.append(run_gate("lint:" + tool, cmd, cwd))
            ran = True
        if shutil.which("golangci-lint") and (p / "go.mod").exists():
            results.append(run_gate("lint:golangci", ["golangci-lint", "run"], cwd)); ran = True
        if (p / "node_modules/.bin/eslint").exists():
            results.append(run_gate("lint:eslint", [str(p / "node_modules/.bin/eslint"), "."], cwd)); ran = True
        if not ran:
            results.append({"name": "lint", "status": "skipped", "detail": "; ".join(reasons) or "no files for a supported linter"})
    if want("secrets"):
        try:
            detail = secret_hits(cwd)
        except SNAPSHOT_ERRORS as e:
            detail = "secret scan failed: " + error_line(e)
        results.append({"name": "secrets:builtin", "status": "fail" if detail else "pass", "detail": detail})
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
    all_skipped = all(r["status"] == "skipped" for r in results)
    if fields and want("routing"):
        results.append(routing_gate(a.task, fields["class"], cwd))
    failed = [r["name"] for r in results if r["status"] == "fail"]
    skipped = [r["name"] for r in results if r["status"] == "skipped"]
    # lint, SAST and audits are optional; a run without tests, or without any result, proves too little to pass
    status = "FAIL" if failed else "INCOMPLETE" if "tests" in skipped or all_skipped else "PASS"
    if vars(a).get("task"):
        runlog_add(dict(event="gates", task=a.task, status=status, failed=failed, skipped=skipped, round=vars(a).get("round", 0)), cwd)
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
            cfg = {"ttl_min": a.ttl_min, "expires": iso(now() + dt.timedelta(minutes=a.ttl_min)), "allow_commit": bool(a.allow_commit), "write_roots": roots}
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


AGY_SESSION_DENY = AGY_DENY + ["command(" + cmd + ")" for cmd in (
    "git reset", "git checkout", "git clean", "git add", "git config", "rm", "mv", "cp", "touch",
    "chmod", "sed -i", "sh", "bash", "curl", "wget", "tee")]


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
        denied = permission_line(err) or permission_line(out)
        out, err = redact(out), redact(err)
        if denied:
            denied = (permission_line(err) or permission_line(out) or "permission denied")[:200]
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
    sc = sub.add_parser("scope"); sc.add_argument("action", choices=["start", "check"])
    sc.add_argument("--name", default="default"); sc.add_argument("--workdir")
    sc.add_argument("--files", default=""); sc.add_argument("--read-only", action="store_true")
    s = sub.add_parser("split"); s.add_argument("action", choices=["create", "collect", "apply", "clean"])
    s.add_argument("--accept-main", action="store_true")
    s.add_argument("--force", action="store_true"); s.add_argument("--slices", nargs="*", default=[]); s.add_argument("--slice"); s.add_argument("--files", nargs="*"); s.add_argument("--patches", nargs="*", default=[])
    g = sub.add_parser("gates"); g.add_argument("--workdir"); g.add_argument("--only"); g.add_argument("--test-cmd")
    rl = sub.add_parser("runlog"); log_parser(rl)
    diff = sub.add_parser("review-diff")
    diff.add_argument("--workdir")
    for parser in (r, g, sc, diff):
        parser.add_argument("--task", required=parser is diff)
        parser.add_argument("--round", type=int, choices=range(100), metavar="0..99", default=0, required=parser is diff)
    gd = sub.add_parser("guard"); gd.add_argument("action", choices=["on", "off", "status"])
    gd.add_argument("--write-root", action="append"); gd.add_argument("--ttl-min", type=int, default=240); gd.add_argument("--allow-commit", action="store_true")
    ap2 = sub.add_parser("agy-permissions"); ap2.add_argument("action", choices=["check", "apply", "print"])
    ap2.add_argument("--with-deny", action="store_true")
    ap2.add_argument("--with-readers", action="store_true", help="also allow cat/head/tail (can read any file, secrets included)")
    sa = sub.add_parser("setup-agy"); sa.add_argument("--with-readers", action="store_true"); sa.add_argument("--if-needed", action="store_true")
    dp = sub.add_parser("doctor"); dp.add_argument("--probe", action="store_true", help="run one cheap headless agy call to verify it can run commands")
    sub.add_parser("version")
    args = sys.argv[1:] if argv is None else argv
    try:
        a = ap.parse_args(args)
    except SystemExit as e:
        if e.code and args[:1] in (["run"], ["scope"]):
            emit([("STATUS", "ERROR"), ("NOTE", "invalid arguments")])
            return EXIT_ERROR
        raise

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
    if a.cmd in ("run", "scope"):
        try:
            if a.cmd == "run" or a.action == "start":
                check_round(a)
            return cmd_run(a) if a.cmd == "run" else cmd_scope(a)
        except RoundLimit as e:
            emit([("STATUS", "REFUSED"), ("REASON", str(e))])
            return EXIT_REFUSED
        except Exception as e:  # Always return a machine-readable status at this CLI boundary.
            emit([("STATUS", "ERROR"), ("RAW", error_line(e))])
            return EXIT_ERROR
        except (SystemExit, KeyboardInterrupt):
            emit([("STATUS", "ERROR"), ("NOTE", "interrupted")]
                 + ([("SCOPE_CHECK", "UNVERIFIED: interrupted; edits may exist, inspect the working tree")] if a.cmd == "run" else []))
            raise
    if a.cmd == "split":
        return cmd_split(a)
    if a.cmd in ("gates", "review-diff"):
        try:
            check_round(a)
        except RoundLimit as e:
            print(json.dumps({"status": "REFUSED", "reason": str(e)}))
            return EXIT_REFUSED
        return cmd_gates(a) if a.cmd == "gates" else review_diff(a)
    if a.cmd == "runlog":
        if a.action == "summary":
            print(json.dumps(runlog_summary(), indent=2)); return 0
        if a.action == "cost":
            print(json.dumps(runlog_cost(), indent=2, sort_keys=True)); return 0
        if a.action != "add":
            return log_event(a)
        entry = {}
        for key, value in (map(redact, kv.split("=", 1)) for kv in a.kv if "=" in kv):
            entry[key] = "[REDACTED]" if detect_leaks(f"{key}={value}") else value
        runlog_add(entry); return 0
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
        print(f"b3: {redact(str(e))}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
