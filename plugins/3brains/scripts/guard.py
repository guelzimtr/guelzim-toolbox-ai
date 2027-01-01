#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""PreToolUse safety net. Active with an unexpired guard, or unsafe guard state."""
import datetime as dt
import fnmatch
import glob
import json
import os
import re
import select
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEPLOY = (re.compile(r"\b(kubectl\s+(apply|delete|replace|rollout)|helm\s+(install|upgrade|uninstall)|terraform\s+(apply|destroy)|"
                r"docker\s+push|npm\s+publish|twine\s+upload|cargo\s+publish|ansible-playbook|systemctl\s+(restart|stop|disable))\b"),
     "deploy/publish command", False)
DENY_CMD = [
    (re.compile(r"\bgit\b[^;&|\n]*?\s(commit|cherry-pick|am|merge|pull|rebase|revert)\b"), "git history change", True),
    (re.compile(r"\bgit\b[^;&|\n]*?\s(push|tag)\b"), "git push/tag", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\sreset\s+--(?:hard|merge|keep)\b"), "git reset", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\sclean\s+-\w*f"), "git clean -f", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\s(?:update-ref|filter-branch)\b"), "git ref/history change", False),
    (re.compile(r"\b(?:pnpm|yarn)\s+[^;&|\n]*?\bpublish\b"), "deploy/publish command", False),
    DEPLOY,
    (re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "remote code piped to shell", False),
]
SECRET_BASENAMES = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "*.p12", "*.pfx", ".npmrc", ".pypirc"]
SECRET_DIRS = {".git", ".ssh", ".aws", ".gnupg"}
STATE_FILES = {"guard.json", "limits.json", "worktrees.json", "scopes.json", ".lock"}
SHELLS = {"sh", "bash", "zsh", "dash"}
SEPARATORS = {";", "&", "&&", "||", "|", "|&", "\n", "(", ")", ";;", ";&", ";;&"}
REDIRECTS = {">", ">>", ">|", "<>", "&>", "&>>", ">&", "<", "<&", "<<", "<<-", "<<<"}
MAX_DEPTH = 8
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
OPERATORS = re.compile(r"<<<|<<-|<<|&>>|&>|>>|>\||>&|<&|<>|&&|\|\||\|&|;;&|;;|;&|[();&|<>\n]")
RESERVED = {"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "!", "{", "}", "coproc"}
BLOCKS = {"{": "}", "do": "done", "if": "fi"}
ANSI_ESCAPE = re.compile(r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})|c(.)|(.))", re.S)
ANSI_CHARS = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b"}


class ParseError(ValueError):
    pass


class Denied(Exception):
    """A refusal raised where no return value can carry it."""


def find_cfg(cwd):
    p = Path(cwd).resolve()
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True, timeout=2)
        if out.returncode == 0 and out.stdout.strip():
            common = Path(out.stdout.strip())
            if common.name == ".git":
                p = common.parent
    except (OSError, subprocess.TimeoutExpired):
        pass
    for d in [p] + list(p.parents):
        sd = d / ".3brains"
        f = sd / "guard.json"
        try:
            if sd.is_symlink():
                return f
            f.lstat()
            return f
        except FileNotFoundError:
            pass
        except OSError:
            return f
    return None


def load_cfg(path):
    strict = {"allow_commit": False, "write_roots": [str(path.parent.parent)], "unsafe": True}
    try:
        if path.parent.is_symlink():
            strict["repair"] = "Remove the symlinked .3brains directory link by hand."
            return strict
        if path.is_symlink():
            strict["repair"] = "Run b3.py guard off to remove the guard.json symlink."
            return strict
        if not stat.S_ISREG(path.lstat().st_mode):
            return strict
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return strict
            cfg = json.load(f)
        exp = dt.datetime.fromisoformat(cfg["expires"].replace("Z", "+00:00"))
        roots = cfg["write_roots"]
        if (not isinstance(cfg["allow_commit"], bool) or not isinstance(roots, list)
                or not roots or any(not isinstance(r, str) or not os.path.isabs(r) or "\0" in r for r in roots)):
            return strict
        if exp < dt.datetime.now(dt.timezone.utc):
            return None
        return {"allow_commit": cfg["allow_commit"], "write_roots": roots}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return strict


def secret_name(name):
    name = name.lower()
    if name in {".env.example", ".env.sample", ".env.template", ".env.dist"}:
        return False
    return (any(glob_match(name, g) for g in SECRET_BASENAMES)
            or bool(re.fullmatch(r"credentials(?:\.(?:json|ya?ml|toml|ini|xml|csv|txt|dat|db|conf|env|properties))?", name)))


def protected(path, mkdir=False):
    return (any(part in SECRET_DIRS for part in path.parts)
            or (secret_name(path.name) and not (mkdir and path.name.lower() == "credentials"))
            or path.name in (".3brains", ".3brains.json")
            or (path.parent.name == ".3brains" and path.name in STATE_FILES))


VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)(?::-([^${}\x60]*))?\}|([A-Za-z_]\w*))")
MKTEMP = re.compile(r"\$\(mktemp((?:\s+[^\s()$\x60;&|<>]+)*)\s*\)")
UNKNOWN = "cannot verify the write target; use a literal path"
LITERAL = "\ue000"
STDIN = "$_xargs_input"  # stands for the arguments that xargs reads
# In the mask of a quoted word, the characters that quotes protect from the shell are replaced.
PROTECTED = str.maketrans("*?[]{},", "\ue010\ue011\ue012\ue013\ue014\ue015\ue016")
UNPROTECTED = str.maketrans("\ue000\ue010\ue011\ue012\ue013\ue014\ue015\ue016", "$*?[]{},")
ESCAPED = str.maketrans({"\ue000": "$", "\ue010": "[*]", "\ue011": "[?]", "\ue012": "[[]", "\ue013": "]", "\ue014": "{", "\ue015": "}", "\ue016": ","})


def spend(count=1):
    global remaining
    remaining -= count
    if remaining < 0:
        raise ValueError("pattern too large")


remaining = 4096


def expand_patterns(raw, cwd, read=False, dots=True, deleting=False):
    pending = [raw]
    while pending:
        value = pending.pop()
        spend()
        brace = re.search(r"\{([^{}]*,[^{}]*)\}", value)
        if brace:
            spend(brace[1].count(",") + 1)
            pending.extend(value[:brace.start()] + choice + value[brace.end():] for choice in brace[1].split(","))
            continue
        if deleting:
            parts = value.split("/")
            count = len(parts)
            while parts and (parts[-1] in ("", ".") or re.fullmatch(r"(?:[*?]|\[[^]]+\])+", parts[-1])):
                parts.pop()
            if len(parts) < count:
                yield "/".join(parts).translate(UNPROTECTED) or ("/" if value.startswith("/") else ".")
        if not glob.has_magic(value):
            yield value.translate(UNPROTECTED)
            continue
        yield value.translate(ESCAPED)
        paths = ["/"]
        for part in os.path.join(str(cwd).translate(PROTECTED), os.path.expanduser(value)).split("/"):
            if not part:
                continue
            if not glob.has_magic(part):
                paths = [os.path.join(d, part.translate(UNPROTECTED)) for d in paths]
                continue
            part = part.translate(ESCAPED)
            matches = []
            for directory in paths:
                try:
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            spend()
                            if wildcard(entry.name, part, dots):
                                matches.append(entry.path)
                except OSError as exc:
                    if not read and not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                        raise
            paths = matches
        yield from paths


class Quoted(str):
    """A word with a quoted part. Its mask shows which wildcards and braces the shell still expands."""
    mask = ""


class SearchGlob(str):
    """A pattern expanded by the search program, even inside quotes."""


class Removed(str):
    """A write target that the command also takes away from its place."""

    def __new__(cls, source):
        target = super().__new__(cls, source)
        if isinstance(source, Quoted):
            target.mask = source.mask
        return target


def distinctive(part):
    return bool(re.search(r"(?:^|/)\.[a-z0-9]|cred|id_|\.(?:env|npmrc|pypirc)\b|\.(?:key|pem|p12|pfx)$", part.lower()))


def glob_match(name, pattern):
    return fnmatch.fnmatchcase(name, pattern.replace("[^", "[!"))


def wildcard(name, pattern, dots):
    return (dots or not name.startswith(".") or pattern.startswith(".")) and glob_match(name, pattern)


def sensitive(path, write, magic=True, mkdir=False, dots=True):
    dirs = SECRET_DIRS if write else SECRET_DIRS - {".git"}
    if any(part in dirs for part in path.parts) or (write and protected(path, mkdir)):
        return True
    if secret_name(path.name) and not mkdir and (write or path.name.lower() != "credentials" or not path.is_dir()):
        return True
    if not magic:
        return False
    if any(any(wildcard(d, part, dots) for d in dirs) for part in path.parts
           if glob.has_magic(part) and distinctive(part)):
        return True
    if not glob.has_magic(path.name):
        return False
    state = write and path.parent.name == ".3brains"
    if not state and not distinctive(path.name):
        return False
    names = {".env", ".env.local", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "private.key", "cert.pem",
             "credentials", "credentials.json", "credentials.yaml", "credentials.yml", "credentials.toml"}
    names.update("x" + p[1:] for p in SECRET_BASENAMES if p.startswith("*."))
    names.update("credentials." + ext for ext in "ini xml csv txt dat db conf env properties".split())
    if write:
        names.add(".3brains.json")
        if glob_match(path.parent.name, ".3brains"):
            names.update(STATE_FILES)
    return any(wildcard(n, path.name.lower(), dots) for n in names)


def check_path(raw, cwd, cfg, bash=False, read=False, deleting=False, mkdir=False):
    if bash and read and raw == "":
        return None  # an empty argument names no file
    if not isinstance(raw, str) or not (raw.strip() or bash and read):  # a blank one, as in tr x ' ', is checked like any name
        return "missing or invalid file path"
    if bash and not read and (any(c in raw for c in "$\x60") or
                              (not os.path.isabs(raw) and "$" in str(cwd))):
        # An empty folder destroys nothing, so mkdir may have an unknown part. The known parts are still checked.
        if not mkdir or STDIN in raw or (not os.path.isabs(raw) and "$" in str(cwd)):
            return UNKNOWN
    if hasattr(raw, "mask"):
        if not glob.has_magic(raw.mask) and not re.search(r"\{[^{}]*,", raw.mask):
            return check_literal(raw.replace(LITERAL, "$"), cwd, cfg, bash, read, deleting, False, mkdir)
        raw = raw.mask
    dots = not bash or isinstance(raw, SearchGlob) or cfg.get("dots", False)
    for value in expand_patterns(raw, cwd, read, dots, deleting):
        denied = check_literal(value, cwd, cfg, bash, read, deleting, mkdir=mkdir, dots=dots)
        if denied:
            return denied


def check_literal(raw, cwd, cfg, bash, read, deleting, magic=True, mkdir=False, dots=True):
    joined = os.path.join(cwd, os.path.expanduser(raw))
    if mkdir and ".3brains" in Path(joined).parts and ".." in Path(joined).parts:
        return f"blocked write to protected path {joined}"
    path = Path(os.path.abspath(joined))
    real = Path(os.path.realpath(joined))
    if sensitive(path, not read, magic, mkdir, dots) or sensitive(real, not read, magic, mkdir, dots):
        if read:
            return f"blocked read of protected path {path}"
        return f"blocked write to protected path {path}"
    if read:
        return None
    if deleting and any(path == root or path in root.parents or real == root or real in root.parents
                        for root in map(Path, cfg["write_roots"])):
        return "blocked deletion of write root or ancestor"
    if bash and str(path) in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
        return None
    roots = [Path(r) for r in cfg["write_roots"]]
    if bash:
        roots.append(Path(tempfile.gettempdir()))
    real_roots = [Path(os.path.realpath(r)) for r in roots]
    if (not any(real == r or r in real.parents for r in real_roots)
            or not any(path == r or r in path.parents for r in roots + real_roots)):
        return f"blocked write outside allowed roots: {path}"
    return None


def ansi_end(text, start):
    """Index of the quote closing a $'...' string whose content begins at start."""
    while start < len(text) and text[start] != "'":
        start += 2 if text[start] == "\\" else 1
    if start >= len(text):
        raise ParseError("unterminated quote")
    return start


def ansi_decode(text):
    def char(m):
        code = next((int(v, base) for v, base in zip(m.group(1, 2, 3, 4), (16, 16, 16, 8)) if v), None)
        if code is not None:
            return chr(code) if code <= 0x10FFFF else ""
        if m.group(5):
            return chr(ord(m.group(5)) & 0x1F)
        ch = m.group(6)
        return ANSI_CHARS.get(ch, ch if ch in "\\'\"?" else "\\" + ch)
    return ANSI_ESCAPE.sub(char, text)


def arithmetic_end(text, start):
    """End of an arithmetic (( ... )) opening at start, or None when it is two nested subshells."""
    end = substitution_end(text, start + 1)
    return end if substitution_end(text, start + 2) == end - 1 else None


def substitution_end(text, start):
    """Find the end of a $(...) expression, respecting nested quotes and parentheses."""
    depth, quote, i = 1, None, start
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = None
        elif text.startswith("$$", i):
            i += 1  # the process id; its second $ starts nothing
        elif text.startswith("$'", i):
            i = ansi_end(text, i + 2)
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if not depth:
                return i
        i += 1
    raise ParseError("unterminated substitution")


def backtick_end(text, start):
    end = start
    while end < len(text) and text[end] != "`":
        end += 2 if text[end] == "\\" else 1
    if end >= len(text):
        raise ParseError("unterminated backtick")
    return end


def embedded_scripts(text):
    """Expansions in arithmetic or unquoted heredocs (quotes in a heredoc are data)."""
    i = 0
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text.startswith("$((", i) and arithmetic_end(text, i + 1):
            end = arithmetic_end(text, i + 1)
            yield from embedded_scripts(text[i + 3:end - 1])
            i = end
        elif text.startswith("$(", i):
            end = substitution_end(text, i + 2)
            yield text[i + 2:end]
            i = end
        elif text[i] == "`":
            end = backtick_end(text, i + 1)
            yield text[i + 1:end]
            i = end
        i += 1


def lex_line(text, start, spans=None):
    """Protect quoted words and substitutions before shlex splits shell punctuation.

    Return one logical line, literal decoding table, and embedded shell commands.
    """
    pieces, literals, nested, special_ops = [], {}, [], {}
    quote, i, conditional = None, start, False
    quoted_keys = set()

    def literal(value, quoted=False):
        key = f"\x01{len(literals)}\x02"
        literals[key] = value
        pieces.append(key)
        if quoted:
            quoted_keys.add(key)
        return key

    def masked(key):
        value = literals[key]
        if key not in quoted_keys:
            return value
        return "\ue001" if value == "$" else value.translate(PROTECTED)

    def command_position(extra=()):
        prefix = re.split(r"[();&|]", "".join(pieces))[-1].split()
        return all(word in RESERVED or word in extra for word in prefix)

    word_start = start
    ranges = []
    while i < len(text):
        ch = text[i]
        if spans is not None and not quote and ch in " \t\r\n();&|<>":
            if i > word_start:
                ranges.append((word_start, i))
            word_start = i + 1
        if ch == "\\" and quote != "'":
            if i + 1 == len(text):
                raise ParseError("unterminated escape")
            if text[i + 1] != "\n":
                value = text[i + 1]
                if quote == '"' and value not in '$`"\\':
                    value = "\\" + value
                literal(LITERAL if value == "$" else value, quoted=True)
            i += 2
            continue
        if not quote and text.startswith("$$", i):
            literal("$$")  # the process id; its second $ starts nothing
            i += 1
        elif not quote and text.startswith('$"', i):
            pass  # a translated string: same as "..."
        elif not quote and text.startswith("$'", i):
            end = ansi_end(text, i + 2)
            literal(ansi_decode(text[i + 2:end]), quoted=True)
            i = end
        elif ch in "'\"" and (not quote or quote == ch):
            if quote:
                quote = None
            else:
                quote = ch
                literal("", quoted=True)  # preserve empty quoted arguments
        elif quote != "'" and ((text.startswith("$((", i) and arithmetic_end(text, i + 1))
                               or (not quote and not conditional and text.startswith("((", i)
                                   and command_position(("for", "time", "-p")) and arithmetic_end(text, i))):
            offset = 3 if text.startswith("$((", i) else 2
            end = arithmetic_end(text, i + offset - 2)
            key = literal(text[i:end + 1], quoted=bool(quote))
            nested.extend((key, script) for script in embedded_scripts(text[i + offset:end - 1]))
            i = end
        elif quote != "'" and text.startswith("$(", i):
            end = substitution_end(text, i + 2)
            nested.append((literal(text[i:end + 1], quoted=bool(quote)), text[i + 2:end]))
            i = end
        elif quote != "'" and ch == "`":
            end = backtick_end(text, i + 1)
            nested.append((literal(text[i:end + 1], quoted=bool(quote)), text[i + 1:end]))
            i = end
        elif quote:
            literal(LITERAL if quote == "'" and ch == "$" else ch, quoted=True)
        elif not conditional and (text.startswith("<(", i) or text.startswith(">(", i)):
            end = substitution_end(text, i + 2)
            nested.append((literal(text[i:end + 1]), text[i + 2:end]))
            i = end
        elif (not conditional and text.startswith("[[", i) and command_position(("time", "-p"))
              and (i + 2 == len(text) or text[i + 2].isspace())):
            conditional = True
            literal("[[")
            i += 1
        elif conditional:
            if (text.startswith("]]", i) and text[i - 1].isspace()
                    and (i + 2 == len(text) or text[i + 2].isspace() or text[i + 2] in ";&|)")):
                conditional = False
                literal("]]")
                i += 1
            else:
                literal(ch)
        elif ch.isdigit() and (i == start or text[i - 1].isspace() or text[i - 1] in ";&|("):
            fd = re.match(r"\d+(?=[<>])", text[i:])
            if fd:
                i += len(fd.group())
                continue
            pieces.append(ch)
        elif text.startswith("<<-", i):
            pieces.append(" ")
            special_ops[literal("<<-")] = "<<-"
            pieces.append(" ")
            i += 2
        elif ch == "\n":
            i += 1
            break
        elif ch == "#" and (i == start or text[i - 1].isspace() or text[i - 1] in ";&|("):
            end = text.find("\n", i)
            i = len(text) if end == -1 else end + 1
            break
        else:
            pieces.append(ch)
        i += 1
    if quote or conditional:
        raise ParseError("unterminated quote")
    # Quotes, escapes and substitutions are already opaque tokens.
    tokens = []
    for token in re.findall(r"[();&|<>]+|[^ \t\r\n();&|<>]+", "".join(pieces)):
        if token in special_ops:
            tokens.append((special_ops[token], True, [], False))
        elif all(ch in "();&|<>" for ch in token):
            # shlex groups adjacent punctuation, even distinct operators.
            tokens.extend((op, True, [], False) for op in OPERATORS.findall(token))
        else:
            scripts = [script for key, script in nested if key in token]
            quoted = any(key in quoted_keys for key in re.findall(r"\x01\d+\x02", token))
            value = re.sub(r"\x01\d+\x02", lambda m: literals[m.group()], token)
            if quoted:
                value = Quoted(value)
                value.mask = re.sub(r"\x01\d+\x02", lambda m: masked(m.group()), token)
            tokens.append((value, False, scripts, quoted))
    if spans is not None:
        if word_start < i:
            ranges.append((word_start, i))
        words = [t for t in tokens if not t[1]]
        if len(words) != len(ranges):
            raise ParseError("ambiguous word boundaries")
        spans.update((id(t), span) for t, span in zip(words, ranges))
    return tokens, i


def command_parts(tokens):
    parts, part = [], []
    for token in tokens:
        if token[1] and token[0] in SEPARATORS:
            parts.append((part, token[0]))
            part = []
        else:
            part.append(token)
    parts.append((part, ""))
    return parts


def redirects(tokens):
    """Separate executable words, write targets and heredoc delimiters."""
    words, targets, inputs, heredocs, here_strings = [], [], [], [], []
    i = 0
    while i < len(tokens):
        value, op, _, _ = tokens[i]
        i += 1
        if not op:
            words.append(value)
            continue
        if value not in REDIRECTS or i == len(tokens) or tokens[i][1]:
            raise ParseError("invalid redirect")
        target, _, _, quoted = tokens[i]
        i += 1
        if value in ("<<", "<<-"):
            heredocs.append((target, value == "<<-", quoted))
        elif value == "<<<":
            here_strings.append(target)
        elif value == "<":
            inputs.append(target)
        elif value in (">", ">>", ">|", "<>", "&>", "&>>", ">&"):
            if value != ">&" or not (target.isdigit() or target == "-"):
                targets.append(target)
    return words, targets, inputs, heredocs, here_strings


WRAPPER_VALUES = {
    "env": {"-u", "--unset", "-C", "--chdir"},
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-D", "--chdir",
             "-C", "--close-from", "-R", "--chroot", "-T", "--command-timeout"},
    "doas": {"-u", "-C"}, "command": set(), "builtin": set(), "exec": {"-a"}, "nohup": set(), "time": {"-o", "--output", "-f", "--format"},
}
# Prefix commands: (options taking a value, other options, arguments before the command)
PREFIXES = {
    "timeout": ({"-s", "--signal", "-k", "--kill-after"}, {"-v", "--verbose", "-f", "-p", "--foreground", "--preserve-status"}, 1),
    "nice": ({"-n", "--adjustment"}, set(), 0),
    "ionice": ({"-c", "--class", "-n", "--classdata"}, {"-t", "--ignore"}, 0),
    "xargs": ({"-a", "--arg-file", "-d", "--delimiter", "-E", "-I", "-L", "-n", "--max-args", "-P", "--max-procs",
               "-s", "--max-chars", "--process-slot-var"},
              {"-0", "--null", "-r", "--no-run-if-empty", "-t", "--verbose", "-p", "--interactive", "-x", "--exit", "-o", "--open-tty", "-i", "--replace"}, 0),
    "setsid": (set(), {"-c", "--ctty", "-f", "--fork", "-w", "--wait"}, 0),
    "stdbuf": ({"-i", "--input", "-o", "--output", "-e", "--error"}, set(), 0),
    "flock": ({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"},
              {"-s", "--shared", "-x", "-e", "--exclusive", "-u", "--unlock", "-n", "--nb", "--nonblock",
               "-o", "--close", "-F", "--no-fork", "--verbose"}, 1),
    "taskset": (set(), {"-a", "--all-tasks", "-c", "--cpu-list"}, 1),
    "chrt": ({"-T", "--sched-runtime", "-P", "--sched-period", "-D", "--sched-deadline"},
             {"-b", "--batch", "-d", "--deadline", "-f", "--fifo", "-i", "--idle", "-o", "--other", "-r", "--rr",
              "-R", "--reset-on-fork", "-a", "--all-tasks", "-v", "--verbose"}, 1),
    "busybox": (set(), set(), 0),
    "uv": ({"--with", "-p", "--python", "--extra", "--group", "--env-file", "--project", "--directory", "--package"},
           {"-q", "--quiet", "-v", "--verbose", "--no-sync", "--frozen", "--locked", "--isolated", "--no-project", "--offline"}, 0),
    "poetry": ({"-C", "--directory", "-P", "--project"},
               {"-q", "--quiet", "-v", "--verbose", "-n", "--no-interaction"}, 0),
}
# After a prefix, the arguments of these are data. Any other unknown command could be a launcher.
READERS = {"grep", "egrep", "fgrep", "rg", "ls", "cat", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "nl", "diff", "cmp",
           "stat", "file", "du", "df", "jq", "test", "[", "true", "false", "sleep", "basename", "dirname", "realpath", "readlink",
           "which", "strings", "md5sum", "sha256sum"}
RUNNERS = {"uv", "poetry"}  # these start a command only through their "run" subcommand
GUARDED = (SHELLS | set(PREFIXES) | set(WRAPPER_VALUES) |
           {"git", "gh", "kubectl", "helm", "terraform", "docker", "npm", "pnpm", "yarn", "twine", "cargo",
            "ansible-playbook", "systemctl", "curl", "wget", "eval", "find", "echo", "printf", "cd",
            "patch", "mkdir", "gzip", "gunzip", "tar", "unzip", "tee", "cp", "mv", "ln", "install", "rm", "unlink", "truncate", "touch", "dd", "sed", "npx", "pnpx", "bunx", "scp", "rsync", "chmod", "chown", "perl"})


def prefix_options(args, valued, flags):
    """Skip known options. Return (remaining args, whether every option was known)."""
    while args and args[0].startswith("-") and args[0] != "-":
        opt = args[0]
        if opt == "--":
            return args[1:], True
        if opt in valued:
            args = args[2:]
        elif opt in flags or opt.split("=", 1)[0] in valued or re.fullmatch(r"-\d+", opt):
            args = args[1:]
        elif opt.startswith("--"):
            return args, False
        else:  # combined short options, the last of which may take a value
            for i, ch in enumerate(opt[1:], 2):
                if "-" + ch in valued:
                    args = args[1 if opt[i:] else 2:]
                    break
                if "-" + ch not in flags:
                    return args, False
            else:
                args = args[1:]
    return args, True


def guarded_name(word):
    name = os.path.basename(word)
    return name in GUARDED or bool(re.fullmatch(r"python(?:3(?:\.\d+)?)?", name))


def prefixed_command(name, args):
    """The command a prefix such as timeout starts, and the arguments before it.

    The word at the command position counts only when it is a known command. Otherwise (unknown option,
    unexpanded variable, another launcher) search for a guarded name anywhere in the arguments.
    """
    valued, flags, count = PREFIXES[name]
    rest, known = prefix_options(args, valued, flags)
    if known and name in RUNNERS:
        if rest and rest[0] != "run" and not any(ch in rest[0] for ch in "$`"):
            return [], args[:len(args) - len(rest)]
        rest, known = prefix_options(rest[1:], valued, flags)
    if known:
        rest = rest[count:]
        if name == "flock" and len(rest) > 1 and rest[0] in ("-c", "--command"):
            return ["sh", "-c", rest[1]], []
        if rest and (guarded_name(rest[0]) or os.path.basename(rest[0]) in READERS):
            return rest, args[:len(args) - len(rest)]
    for i, arg in enumerate(args):
        if guarded_name(arg):
            return args[i:], args[:i]
        if name == "flock" and arg in ("-c", "--command") and i + 1 < len(args):
            return ["sh", "-c", args[i + 1]], []
    return (rest, args[:len(args) - len(rest)]) if known else ([], args)


def option_values(args, short, *long):
    """Values of an option: attached, separate, or last in a cluster of short options (tar -xC dir)."""
    for a, following in zip(args, args[1:] + ["$"]):
        match = short and re.match(rf"-(?!-)[A-Za-z0-9]*?{short}(.*)", a, re.S)
        if match:
            yield match[1] or following
        elif a.partition("=")[0] in long:
            yield a.partition("=")[2] or following


def strip_wrappers(words, cwd, cfg):
    """Peel off simple command wrappers and their common options."""
    args = list(words)
    budget = len(args) + MAX_DEPTH
    while args:
        budget -= 1
        if budget < 0:
            raise ValueError("too many wrappers")
        if ASSIGNMENT.match(args[0]):
            args.pop(0)
            continue
        name = os.path.basename(args[0])
        if name in PREFIXES:
            args, before = prefixed_command(name, args[1:])
            if name == "xargs" and args:
                # its input can name any file, so a write command gets a target that cannot be verified
                marks = [value for value in option_values(before, "I", "--replace") if value != "$"]
                if "--replace" in before or "-i" in before:
                    marks = ["{}"]
                args = [a.replace(marks[-1], STDIN) for a in args] if marks and marks[-1] else args + [STDIN]
            elif name in RUNNERS:
                for value in option_values(before, "C" if name == "poetry" else "", "--directory"):
                    cwd = enter(cwd, value)
                for value in option_values(before, "", "--env-file"):
                    denied = check_path(value, cwd, cfg, True, read=True)
                    if denied:
                        raise Denied(denied)
            continue
        if name not in WRAPPER_VALUES:
            break
        args.pop(0)
        while args and args[0].startswith("-"):
            opt = args.pop(0)
            if opt == "--":
                break
            if name == "command" and opt in ("-v", "-V"):
                return [], cwd
            if name in ("env", "sudo") and not opt.startswith("--"):
                match = re.match(r"-[i0v]*(S|C|u)" if name == "env" else r"-[nEHk]*([Dug])", opt)
                if match:
                    if opt[match.end():]:
                        args.insert(0, opt[match.end():])
                    opt = "-" + match[1]
            if name == "env" and (opt in ("-S", "--split-string") or opt.startswith("--split-string=")):
                if "=" not in opt and not args:
                    raise ParseError("missing env split string")
                value = opt.split("=", 1)[1] if "=" in opt else args.pop(0)
                try:
                    budget -= 1
                    if budget < 0:
                        raise ValueError("too many split strings")
                    args = shlex.split(value.replace(LITERAL, "$")) + args
                except ValueError as e:
                    raise ParseError(str(e)) from e
                continue
            if opt in WRAPPER_VALUES[name] and args:
                value = args.pop(0)
                if opt == "--chdir" or (name, opt) in (("env", "-C"), ("sudo", "-D")):
                    cwd = enter(cwd, value)
            elif opt.startswith("--chdir="):
                cwd = enter(cwd, opt.split("=", 1)[1])
    return args, cwd


def git_command(args, cwd):
    args = list(args)
    while args and args[0].startswith("-"):
        opt = args.pop(0)
        if opt == "--":
            break
        if opt in ("-c", "--config-env") or opt.startswith(("-c", "--config-env=")):
            value = args.pop(0) if opt in ("-c", "--config-env") and args else (
                opt[2:] if opt.startswith("-c") else opt.partition("=")[2])
            key = value.partition("=")[0].lower()
            if key.startswith("alias.") or key in {"core.hookspath", "core.sshcommand", "core.pager",
                                                   "core.fsmonitor", "diff.external"}:
                return ["blocked-config"], cwd
        elif opt == "-C" and args:
            cwd = enter(cwd, args.pop(0))
        elif opt.startswith("-C") and len(opt) > 2:
            cwd = enter(cwd, opt[2:])
        elif opt in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix") and args:
            args.pop(0)
    return args, cwd


def short_flag(args, flag):
    return any(a.startswith("-") and not a.startswith("--") and flag in a[1:] for a in args)


def long_flag(args, *names):
    """Git accepts prefixes of long options, including before an attached value."""
    for arg in args:
        key = arg.split("=", 1)[0]
        if key.startswith("--") and len(key) > 2 and any(name.startswith(key) for name in names):
            return True
    return False


def branch_mutation(args):
    options = iter(args)
    for opt in options:
        if opt == "--":
            break
        if opt in ("-u", "--set-upstream-to", "--format", "--sort", "--points-at"):
            next(options, None)
        elif long_flag([opt], "--delete", "--force", "--move"):
            return True
        elif opt.startswith("-") and not opt.startswith("--"):
            for flag in opt[1:]:
                if flag == "u":
                    break  # the rest is an upstream name
                if flag in "dDfmMC":
                    return True
    return False


GIT_BUILTINS = set("""add am apply archive bisect blame branch bundle cat-file check-attr check-ignore checkout
    cherry cherry-pick clean clone commit config describe diff diff-tree fetch filter-branch for-each-ref format-patch
    fsck gc grep help init log ls-files ls-remote ls-tree merge merge-base mv notes pull push range-diff rebase reflog
    remote reset restore rev-list rev-parse revert rm shortlog show show-ref sparse-checkout stash status submodule
    switch symbolic-ref tag update-index update-ref version worktree""".split())


def git_block(args, cwd, cfg, depth=0):
    args, cwd = git_command(args, cwd)
    if not args:
        return None
    sub, rest = args[0], args[1:]
    if sub == "blocked-config":
        return "git configuration override"
    if sub == "config":
        pos = operands(rest, {"-f", "--file", "--blob", "--default", "--type", "--comment"})
        flags = {a.partition("=")[0] for a in rest if a.startswith("-")}
        if "-e" in flags or long_flag(rest, "--set", "--add", "--unset", "--unset-all", "--edit", "-e", "--replace-all",
                    "--rename-section", "--remove-section") or pos[:1] in (["set"], ["unset"], ["edit"],
                                                                          ["rename-section"], ["remove-section"]):
            return "git config mutation"
        if len(pos) >= 2 and pos[0] not in ("get", "list") and not flags & {
                "--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}:
            return "git config mutation"
    if sub == "remote" and (operands(rest) or [""])[0] in {
            "add", "set-url", "remove", "rm", "rename", "set-head", "set-branches", "prune"}:
        return "git remote mutation"
    if sub == "fetch":
        pos = operands(rest, {"--depth", "--deepen", "--shallow-since", "--shallow-exclude", "--filter",
                              "--upload-pack", "--server-option", "-o", "-j", "--jobs", "--refmap", "--negotiation-tip"})
        mappings = [a.partition("=")[2] for a in rest if a.startswith("--refmap=")]
        mappings.extend(rest[i + 1] for i, arg in enumerate(rest[:-1]) if arg == "--refmap")
        for spec in pos[1:] + mappings:
            dest = spec.partition(":")[2]
            if dest and not dest.startswith(("refs/remotes/", "refs/tags/")):
                return "git fetch into local branch"
    if sub == "reflog" and any(a in ("expire", "delete", "drop") for a in rest):
        return "git reflog mutation"
    if sub == "prune" and not ("-n" in rest or "--dry-run" in rest):
        return "git prune"
    if sub == "gc" and any(a.lower() in ("--prune=now", "--prune=all") for a in rest):
        return "git gc --prune"
    if sub not in GIT_BUILTINS:
        if depth >= MAX_DEPTH:
            return "git alias recursion"
        try:
            result = subprocess.run(["git", "config", "--get", "alias." + sub], cwd=cwd,
                                    capture_output=True, text=True, timeout=2)
            if result.returncode == 0:
                alias = result.stdout.strip()
                if alias.startswith("!"):
                    shlex.split(alias[1:])
                    return check_shell(alias[1:] + " " + shlex.join(rest), cwd, cfg, depth + 1)
                expanded = shlex.split(alias)
                if not expanded:
                    return "empty git alias"
                return inspect_words(["git"] + expanded + rest, cwd, cfg, depth + 1)
            if result.returncode != 1:
                return "cannot inspect git alias"
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return "cannot inspect git alias"
    if sub in {"commit", "cherry-pick", "am", "merge", "pull", "rebase", "revert"} and not cfg["allow_commit"]:
        return f"git {sub}"
    if sub in {"update-ref", "filter-branch"}:
        return f"git {sub}"
    if sub == "branch" and branch_mutation(rest):
        return "git branch mutation"
    if sub == "push":
        return "git push"
    if sub == "tag":
        listing = {"--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"}
        options = rest[:rest.index("--")] if "--" in rest else rest
        if long_flag(options, "--delete", "--force", "--annotate", "--sign", "--local-user", "--message", "--file") or any(
                short_flag(options, flag) for flag in "dfasumF"):
            return "git tag creation/deletion"
        if rest and not (short_flag(options, "l") or short_flag(options, "v") or "--verify" in options
                         or any(a.split("=", 1)[0] in listing or a.startswith("-n") for a in options)
                         or not operands(rest, {"--sort", "--format"})):
            return "git tag creation/deletion"
    if sub == "reset" and long_flag(rest, "--hard", "--merge", "--keep"):
        return "git reset discards changes"
    if sub == "clean" and (long_flag(rest, "--force") or short_flag(rest, "f")):
        return "git clean -f"
    if sub == "restore":
        staged = "--staged" in rest or any(re.fullmatch(r"-[Sp]*S[Sp]*", a) for a in rest)
        if not (staged and not long_flag(rest, "--worktree") and not short_flag(rest, "W")):
            return "git restore discards changes"
    if sub == "switch" and (long_flag(rest, "--force", "--discard-changes", "--force-create") or short_flag(rest, "f") or short_flag(rest, "C")):
        return "git switch discards changes"
    if sub == "stash" and (not rest or rest[0] not in ("list", "show")):
        return "git stash"
    if sub == "worktree" and rest and rest[0] == "remove" and (long_flag(rest, "--force") or short_flag(rest[1:], "f")):
        return "git worktree remove --force"
    if sub == "worktree" and rest[:1] == ["add"] and short_flag(rest, "B"):
        return "git worktree add resets a branch"
    if sub == "checkout":
        if (any(a in ("--", ".") for a in rest) or long_flag(
                rest, "--force", "--patch", "--ours", "--theirs", "--pathspec-file-nul", "--pathspec-from-file") or any(short_flag(rest, flag) for flag in "fpB")):
            return "git checkout discards changes"
        positional = operands(rest, {"-b", "-B", "--orphan", "--conflict"})
        if len(positional) > 1:
            return "git checkout pathspec"
        if positional and positional != ["-"]:
            try:
                ref = subprocess.run(["git", "rev-parse", "--verify", "-q", positional[0] + "^{commit}"],
                                     cwd=cwd, capture_output=True, timeout=5)
                if ref.returncode:
                    return "git checkout pathspec"
            except (OSError, subprocess.TimeoutExpired):
                return "git checkout pathspec"
    return None


def operands(args, valued=(), clusters=True):
    """Return positional arguments, skipping options and their known values."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            out.extend(args[i:])
            break
        if a in valued or (clusters and re.fullmatch(r"-[A-Za-z0-9]{2,}", a) and "-" + a[-1] in valued
                           and not any("-" + ch in valued for ch in a[1:-1])):
            i += 1
        elif not a.startswith("-") or a == "-":
            out.append(a)
    return out


TRANSFER_VALUES = {
    "scp": {"-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-X"},
    "rsync": {"-e", "-f", "-T", "-B", "-M"} | {"--" + opt for opt in """rsh rsync-path exclude include exclude-from include-from
        files-from filter backup-dir suffix chmod chown log-file log-file-format out-format port password-file bwlimit compare-dest
        copy-dest link-dest temp-dir partial-dir timeout contimeout max-size min-size max-delete info debug compress-level block-size
        remote-option modify-window sockopts address iconv skip-compress""".split()},
}


def is_remote(path):
    """host:path, user@host:path, host::module or a URL. A slash before the colon makes the path local."""
    return bool(re.match(r"\[[^/]*\]:|[^/:]+:", path))


def tar_options(args):
    """Rewrite the old style (tar xf a.tar) with dashes. Its values follow in the order of the letters."""
    if not args or not re.fullmatch(r"[A-Za-z]+", args[0]):
        return args
    it = iter(args[1:])
    out = [part for ch in args[0] for part in (["-" + ch, next(it, "$")] if ch in "bCfFgHIKLNTVX" else ["-" + ch])]
    return out + list(it)


def enter(cwd, target):
    """The folder after cd. It stays unknown until an absolute path is given."""
    joined = os.path.join(cwd, os.path.expanduser(target))
    return "$UNKNOWN" if "$" in joined else os.path.abspath(joined)


def tar_extracts(args):
    return short_flag(args, "x") or long_flag(args, "--extract", "--get")


def arrivals(dest, sources, cwd, dots):
    """Paths that the sources get inside the folder dest. The shell expands wildcards in the source, not in dest."""
    for src in sources:
        src = getattr(src, "mask", src)
        base = os.path.basename(src.rstrip("/"))
        if not glob.has_magic(base) or distinctive(base):
            yield os.path.join(dest, base)
        if glob.has_magic(base) and ":" not in src.split("/")[0]:
            for match in expand_patterns(src.rstrip("/"), cwd, True, dots):
                name = os.path.basename(match)
                if os.path.lexists(os.path.join(cwd, match)):
                    yield os.path.join(dest, name.replace("$", LITERAL))  # a real name, not a variable


def write_targets(name, args, cwd, dots=False):
    if name == "mkdir":
        return [v for k, v in split_options(args, "m", {"--mode"}) if not k]
    if name in ("gzip", "gunzip"):
        opts = list(split_options(args, "S", {"--suffix"}))
        if any(k in ("-c", "--stdout", "--to-stdout", "-t", "--test", "-l", "--list") for k, v in opts):
            return []
        return [v for k, v in opts if not k]
    if name == "patch":
        opts = list(split_options(args, "dorBDFgipVxYz", {"--directory", "--output", "--reject-file", "--input",
                            "--prefix", "--ifdef", "--fuzz", "--get", "--strip", "--version-control", "--debug",
                            "--basename-prefix", "--suffix", "--quoting-style", "--read-only"}))
        if any(k in ("--dry-run", "-C", "--check") for k, v in opts):
            return []
        dirs = [v for k, v in opts if k in ("-d", "--directory")]
        original = next((v for k, v in opts if not k), ".")
        files = [v for k, v in opts if k in ("-o", "--output", "-r", "--reject-file") and v != "-"]
        return dirs + [os.path.join(dirs[-1], v) for v in files + [original]] if dirs else files + [original]
    if name == "git":
        cmd, where = git_command(args, cwd)
        if cmd and cmd[0] == "apply":
            opts = list(split_options(cmd[1:], "pC", {"--directory", "--include", "--exclude", "--whitespace", "--build-fake-ancestor"}))
            flags = {k for k, v in opts}
            if "--apply" not in flags and flags & {"--check", "--stat", "--numstat", "--summary"}:
                return []
            return [where] + [os.path.join(where, v) for k, v in opts if k == "--directory"]
        if cmd and cmd[0] in ("diff", "log", "show"):
            return [os.path.join(where, a.partition("=")[2] or following)
                    for a, following in zip(cmd, cmd[1:] + ["$"]) if a.partition("=")[0] == "--output"]
        if cmd and cmd[0] == "rm" and short_flag(cmd, "r") and "--cached" not in cmd:
            return [Removed(os.path.join(where, p)) for p in operands(cmd[1:])]
    if name == "tar":
        args = tar_options(args)
        if tar_extracts(args):
            return [] if short_flag(args, "O") or "--to-stdout" in args else list(option_values(args, "C", "--directory")) or ["."]
        writes = any(short_flag(args, flag) for flag in "cru") or long_flag(args, "--create", "--append", "--update")
        return [value for value in option_values(args, "f", "--file") if writes and value != "-"]
    if name == "unzip":
        return [] if any(re.match(r"-[a-zA-Z]*[lptzZv]", a) for a in args) else list(option_values(args, "d")) or ["."]
    if name == "sort":
        return list(option_values(args, "o", "--output"))
    if name == "mktemp":
        return operands(args, {"-p", "--suffix"}) + [v for v in option_values(args, "p", "--tmpdir") if v != "$"]
    if name in ("scp", "rsync"):
        pos = operands(args, TRANSFER_VALUES[name])
        if len(pos) < 2:
            return []
        dest = pos[-1]
        targets = [dest]
        if dest.endswith("/") or os.path.isdir(os.path.join(cwd, dest)):
            targets.extend(arrivals(dest, pos[:-1], cwd, dots))
        return targets
    if name in ("chmod", "chown"):
        pos = operands(args, {"--reference", "--from"})
        if any(a.startswith("--reference") for a in args) or (name == "chmod" and any(
                re.fullmatch(r"-[rwxXstugo]+", a) for a in args)):
            return pos
        return pos[1:]
    if name == "perl" and short_flag([a for a in args if not a.startswith(("-M", "-m", "-I"))], "i"):
        pos = operands(args, {"-e", "-E"})
        return pos if short_flag(args, "e") or short_flag(args, "E") else pos[1:]
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name == "sed":
        if not any(a.startswith("--in-place") or (a.startswith("-") and not a.startswith(("--", "-e", "-f"))
                   and "i" in a[1:]) for a in args):
            return []
        rest = operands(args, {"-e", "--expression", "-f", "--file"}, clusters=False)  # -ie means suffix "e"
        if rest and rest[0] == "":
            rest.pop(0)
        explicit = any(a.startswith(("-e", "-f", "--expression", "--file")) for a in args)
        return rest if explicit else rest[1:]
    if name in ("cp", "mv", "ln", "install"):
        valued = {"-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-o", "--owner", "-g", "--group"}
        pos = operands(args, valued)
        target = next(option_values(args, "t", "--target-directory"), None)
        if name == "install" and ("--directory" in args or short_flag(args, "d")):
            return pos
        if name == "ln" and len(pos) == 1 and target is None:
            return [os.path.basename(pos[0])]
        if not pos and target is None:
            return []
        sources = pos if target is not None else pos[:-1]
        target = target if target is not None else pos[-1]
        targets = [target]
        if os.path.isdir(os.path.join(cwd, target)) or len(sources) > 1:
            targets.extend(arrivals(target, sources, cwd, dots))
        return targets + [Removed(src) for src in sources] if name == "mv" else targets
    if name == "truncate":
        return operands(args, {"-s", "--size", "-r", "--reference"})
    if name == "touch":
        return operands(args, {"-r", "--reference", "-d", "--date", "-t"})
    if name in ("tee", "rm", "unlink"):
        return operands(args)
    return []


GH_READ = {
    "pr": {"view", "list", "diff", "checks", "status"}, "issue": {"view", "list", "status"},
    "repo": {"view", "list"}, "run": {"view", "list", "watch"}, "workflow": {"view", "list"},
    "release": {"view", "list"}, "label": {"list"}, "gist": {"view", "list"}, "auth": {"status"},
}


def gh_read(args):
    words = iter(args)
    group, get, fields = "", False, False
    for arg in words:
        key, eq, value = arg.partition("=")
        if key in ("-R", "--repo", "--hostname"):
            if not eq:
                next(words, None)
            continue
        if arg.startswith("-R"):
            continue
        if not group:
            if arg in ("search", "status", "version", "help", "-h", "--help", "--version"):
                return True
            if arg not in GH_READ and arg != "api":
                return False
            group = arg
        elif group != "api":
            if group == "auth" and any(re.match(r"^(?:--show-token(?:=|$)|-(?!-)[^=]*t)", opt) for opt in words):
                return False
            return ("list" if arg == "ls" else arg) in GH_READ[group] or arg in ("-h", "--help")
        elif key == "--input":
            return False
        elif key == "--method":
            if (value if eq else next(words, "")) != "GET":
                return False
            get = True
        elif key in ("--field", "--raw-field"):
            fields = True
            if not eq:
                next(words, None)
        elif arg.startswith("-") and not arg.startswith("--"):
            for i, flag in enumerate(arg[1:], 2):
                if flag in "XfFHqt":
                    val = arg[i:].lstrip("=") or next(words, "")
                    if flag == "X":
                        if val != "GET":
                            return False
                        get = True
                    elif flag in "fF":
                        fields = True
                    break
    return not fields or get


def fallback(cmd, cfg):
    for match in re.finditer(r"\bgit\b(?=[^;&|\n]*?\sbranch\b([^;&|\n]*))", cmd):
        if branch_mutation(match[1].split()):
            return "blocked git branch mutation. Ask the user for explicit authorization."
    for match in re.finditer(r"\bgh\b(?=([^;&|\n]*))", cmd):
        if not gh_read(match[1].replace('"', "").replace("'", "").split()):
            return "blocked GitHub mutation. Ask the user for explicit authorization."
    for rx, label, commit_rule in DENY_CMD:
        if rx.search(cmd) and not (commit_rule and cfg["allow_commit"]):
            return f"blocked {label}. Ask the user for explicit authorization."
    return None


DOTS = re.compile(r"dotglob|glob_?dots|globignore|bashopts|[*?\]]\([^()\n]*D", re.I)
TOPLEVEL = re.compile(r"\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)")
GIT_ENV = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM",
           "GIT_IMPLICIT_WORK_TREE", "GIT_PREFIX", "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_INDEX_FILE"}
GIT_TAINT = re.compile(r"GIT_\w+\+?=|\b(?:" + "|".join(sorted(GIT_ENV)) +
                       r"|GIT_CONFIG\w*)\b|(?<!\$)(?<!\$\{)\bPATH\b"
                       r"|\bhash\s+(?!-r\s*(?:[;&|\n]|$))[-\"'$`\\{]|\bgit\s*\(\s*\)|\bfunction\s+git\b|\balias\s+[^;\n]*\bgit=")


SEARCHERS = {"grep", "egrep", "fgrep", "rg"}
PIPE_READERS = SEARCHERS | {"head", "tail", "wc", "cut", "tr"}  # sort and uniq can write a file
# The only other commands that may share a call with printed text: none can run text or change the shell, except for its folder
COMPANIONS = {"cd", "ls", "cat", "touch", "mkdir", "pwd", "true", "head", "tail", "wc", "diff", "stat"}
# sed scripts behind xargs: one substitution without the flags e (run a program) and w (write a file)
SUBSTITUTION = re.compile(r"s([^\\\w\s])(?:\\.|(?!\1)[^\\\n])*\1(?:\\.|(?!\1)[^\\\n])*\1[gIip0-9]*")


def inert_arguments(cmd):
    """Return the raw scan and the number of leading words to scan per simple command.

    Printed text is only harmless while nothing else in the call can run it, so one command outside COMPANIONS keeps the full scan."""
    if any(c in cmd for c in ("#", "\\\n", "\x01", "\x02", "<<", "((", "[[")) or re.search(r"\$\{?(?:_|BASH_)", cmd):
        return cmd, {}
    try:
        spans = {}
        parts, cursor = [], 0
        while cursor < len(cmd):
            tokens, cursor = lex_line(cmd, cursor, spans)
            if tokens and tokens[-1][1] and tokens[-1][0] in ("|", "|&", "&&", "||"):
                return cmd, {}
            for number, (part, sep) in enumerate(command_parts(tokens)):
                parts.append(((cursor, number), part, sep))
        if any(sep not in ("", ";", "&", "&&", "||", "|") or
               part and part[0][0] in RESERVED | {"for", "select", "case", "function", "time"}
               for _, part, sep in parts):
            return cmd, {}
        raw, limits, safe, others = list(cmd), {}, True, []
        for index in reversed(range(len(parts))):
            location, part, sep = parts[index]
            reader = index > 0 and parts[index - 1][2] == "|"
            if sep != "|":
                safe = True
            if not safe or not part or any(op or scripts or re.search(r"`|\$[([]|\$\{(?![a-zA-Z_]\w*\})|\$\w+\[", value)
                                          for value, op, scripts, _ in part):
                safe = False
                others.append(part)
                continue
            words = [t[0] for t in part]
            pos = int(words[0] in ("command", "builtin") and not part[0][3])
            if pos >= len(words) or part[pos][3]:
                safe = False
                others.append(part)
                continue
            name, args = words[pos], words[pos + 1:]
            safe = name in PIPE_READERS if reader else (
                name in SEARCHERS or name == "echo" or
                name == "printf" and args and not args[0].startswith("-") and
                not re.search(r"[$*?\[{}~]", getattr(args[0], "mask", args[0]).replace("\ue001", "$")) or
                name == "git" and args and not part[pos + 1][3] and args[0] in ("commit", "log", "grep"))
            if name == "rg" and any(a.startswith(("--pre", "--hostname-bin")) or "$" in a for a in args):
                safe = False
            if name == "git" and any(a.startswith(("--o", "-O")) or re.search(r"[$*?\[{~]", getattr(a, "mask", a)) for a in args):
                safe = False  # --output writes a file, -O starts a program
            if safe:
                limits[location] = pos + 1
                for token in part[pos + 1:]:
                    start, end = spans[id(token)]
                    raw[start:end] = " " * (end - start)
            else:
                others.append(part)
        for part in others:
            if not part:
                continue
            word, op, _, quoted = part[0]
            if (op or quoted or word not in COMPANIONS and not (
                    word == "git" and len(part) > 1 and not part[1][3] and part[1][0] in ("status", "add"))):  # diff and show can write a file
                return cmd, {}
            if any(t[1] or re.search(r"`|[<>]\(|\$[([]|\$\{(?![a-zA-Z_]\w*\})|\$\w+\[", TOPLEVEL.sub("", t[0])) for t in part):
                return cmd, {}
        return "".join(raw), limits
    except (ParseError, ValueError, KeyError, IndexError, RecursionError):
        return cmd, {}


def check_shell(cmd, cwd, cfg, depth=0, state=None):
    # A decoded option in a later word or nested shell also affects earlier checks.
    if depth and "retry" in cfg:
        return check_script(cmd, cwd, cfg, depth, state)
    scan, limits = inert_arguments(cmd) if not depth else (cmd, {})
    dots = DOTS.search(scan) or os.getenv("GLOBIGNORE") or "dotglob" in os.getenv("BASHOPTS", "").lower()
    git_unknown = GIT_TAINT.search(scan) or any(k in GIT_ENV or k.startswith("GIT_CONFIG") for k in os.environ)
    cfg = dict(cfg, inert=limits, retry=False, dots=bool(dots), git_unknown=bool(git_unknown))
    result = check_script(cmd, cwd, cfg, depth, state)
    if not result and cfg["retry"]:
        return check_script(cmd, cwd, cfg, depth, state)
    return result


def check_script(cmd, cwd, cfg, depth, state):
    global remaining
    if not depth:
        remaining = 4096
    if depth > MAX_DEPTH:
        return "command nesting too deep"
    try:
        if depth:
            shell_options(cmd, cfg)
        return parse_shell(cmd, cwd, cfg, depth, state)
    except ParseError:
        if state is not None:
            state["cwd"] = "$UNKNOWN"
        return fallback(cmd, cfg)
    except Denied as e:
        return str(e)
    except (OSError, ValueError, RecursionError):
        return "could not inspect path or pattern"


TEST_COMMANDS = {"go": (["test"],), "cargo": (["test"], ["t"], ["bench"], ["nextest"]), "npm": (["test"], ["t"]),
                 "pnpm": (["test"], ["t"]), "yarn": (["test"],)}
# Options with a value: short, long
SEARCH_VALUES = {
    "rg": ("ABCEMTdefgjmrt", {"--" + opt for opt in """after-context before-context context encoding max-columns type-not max-depth regexp
        file glob iglob threads max-count replace type type-add type-clear color colors context-separator field-context-separator
        field-match-separator max-filesize path-separator pre pre-glob engine sort sortr dfa-size-limit regex-size-limit
        ignore-file hostname-bin hyperlink-format generate""".split()}),
    "grep": ("ABCDdefm", {"--" + opt for opt in """after-context before-context context regexp file max-count include exclude
        exclude-dir exclude-from label binary-files devices directories""".split()}),
}


def read_targets(name, args):
    if name in {"ls", "test", "[", "[[", "stat", "file", "echo", "printf", "basename", "dirname", "realpath",
                "readlink", "for", "true", "false"}:
        return []
    if name in ("cd", "pushd", "popd", "mktemp", "eval", "npx", "pnpx", "bunx", "mkdir", "rmdir"):
        return []
    words = [a for a in args if not a.startswith(("-", "+"))]  # a toolchain: cargo +nightly test
    if words[:1] in TEST_COMMANDS.get(name, ()):
        return []  # names of tests and packages
    if name == "pytest":
        return operands(args, {"-k", "-m"})
    if name == "tar":
        args = tar_options(args)
        folders = [] if tar_extracts(args) else list(option_values(args, "C", "--directory"))
        return folders + operands(args, {"--exclude", "--exclude-from", "-X", "-C", "--directory"})
    if name == "rsync":
        return [path.partition(":")[2] if is_remote(path) else path for path in operands(args, TRANSFER_VALUES[name])]
    if name == "make":
        return list(option_values(args, "f", "--file", "--makefile"))
    if name == "jq":
        paths, program, it = [], True, iter(args)
        for arg in it:
            if arg in ("--args", "--jsonargs"):
                break  # the rest are values
            if arg in ("--arg", "--argjson", "--slurpfile", "--rawfile"):
                next(it, None)
                value = next(it, "-")
                if arg.endswith("file"):
                    paths.append(value)
            elif arg in ("-L", "--indent"):
                next(it, None)
            elif arg == "--from-file" or re.fullmatch(r"-[A-Za-z]*f", arg):
                paths.append(next(it, "-"))
                program = False
            elif not arg.startswith("-"):
                if not program:
                    paths.append(arg)
                program = False
        return paths
    if name in ("sed", "awk", "gawk", "mawk"):
        paths, program = [], True
        it = iter(args)
        for arg in it:
            if arg in ("-f", "--file"):
                paths.append(next(it, "-"))
                program = False
            elif arg.startswith(("-f", "--file=")):
                paths.append(arg[2:] if arg.startswith("-f") else arg.partition("=")[2])
                program = False
            elif arg in ("-e", "--expression") and name == "sed":
                next(it, None)
                program = False
            elif name == "sed" and arg.startswith(("-e", "--expression=")):
                program = False
            elif arg in ("-v", "-F") and name.endswith("awk"):
                next(it, None)
            elif not arg.startswith("-") or arg == "-":
                if not program:
                    paths.append(arg)
                program = False
        return paths
    if name in ("python", "python3", "node", "perl", "ruby") or re.fullmatch(r"python3\.\d+", name):
        option = "c" if name.startswith("python") else "e"
        for i, arg in enumerate(args):
            if arg == "-m" and option == "c" and args[i + 1:i + 2] == ["pytest"]:
                return read_targets("pytest", args[i + 2:])
            if arg.startswith("-") and not arg.startswith("--") and option in arg:
                return args[i + (2 if arg.endswith(option) else 1):]
            if not arg.startswith("-"):
                break
    if name == "git":
        cmd, _ = git_command(args, ".")
        if cmd[:1] == ["grep"]:
            return read_targets("grep", cmd[1:])
        if cmd and cmd[0] in ("commit", "log", "diff", "show", "cat-file"):
            paths = operands(cmd[1:], {"-m", "--message", "--grep", "--output", "--author", "--format", "--date", "-n", "-S", "-G"})
            return [p.partition(":")[2] if ":" in p else p for p in paths]
    if name == "git" and (git_command(args, ".")[0] or [""])[0] in {
            "check-ignore", "ls-files", "status", "switch", "branch", "checkout", "merge", "rebase", "fetch", "pull", "push",
            "tag", "worktree", "rev-parse", "rev-list", "merge-base", "describe", "cherry-pick", "revert", "remote", "reset"}:
        return []
    if name == "find":
        return find_expression(args)[0]
    if name in ("grep", "egrep", "fgrep", "rg"):
        pattern, paths = True, []
        for key, value in split_options(args, *SEARCH_VALUES["rg" if name == "rg" else "grep"]):
            if key in ("-e", "--regexp"):
                pattern = False
            elif key in ("-f", "--file"):
                pattern = False
                paths.append(value)
            elif key in ("-g", "--glob", "--iglob", "--include"):
                if value and not value.startswith("!"):
                    paths.append(SearchGlob(value))
            elif key == "--files":
                pattern = False
            elif not key:
                if not pattern:
                    paths.append(value)
                pattern = False
        return paths
    if name == "curl":
        args = [value for key, value in transfer_options(name, args) if value and key != "--data-raw"
                and (key not in ("-d", "--data", "--json", "--data-ascii", "--data-binary", "--data-urlencode")
                     or value.startswith("@"))]
    paths = []
    for arg in args:
        if not arg or (name in ("curl", "wget") and arg.startswith(("https://", "http://", "ftp://"))):
            continue
        if name == "dd" and arg.startswith("if="):
            paths.append(arg[3:])
            continue
        if "=" in arg:
            paths.append(arg)
            arg = arg.partition("=")[2]
        if name == "curl":
            arg = re.sub(r"^-[TFd]", "", arg)
            if "@" in arg or "<" in arg:
                arg = re.split(r"[@<]", arg, maxsplit=1)[1].partition(";")[0]
        elif arg.startswith("@"):
            arg = arg[1:]
        if name == "scp" and ":" in arg:
            paths.append(arg.partition(":")[2] or ".")
        if arg:
            paths.append(arg)
    return paths


def split_options(args, short, long):
    """Yield (option, value) pairs, and ("", argument) for the others. A cluster ends at an option with a value."""
    it = iter(args)
    for arg in it:
        if arg == "--":
            yield from (("", a) for a in it)
        elif arg.startswith("--"):
            key, eq, value = arg.partition("=")
            yield key, value if eq or key not in long else next(it, "$")
        elif arg.startswith("-") and arg != "-":
            for i, ch in enumerate(arg[1:], 2):
                if ch in short:
                    yield "-" + ch, arg[i:] or next(it, "$")
                    break
                yield "-" + ch, ""
        else:
            yield "", arg


# Files that curl and wget write besides the download itself
TRANSFER_LOGS = {
    "curl": {"-D", "--dump-header", "-c", "--cookie-jar", "--trace", "--trace-ascii", "--stderr", "--etag-save", "--libcurl",
             "--hsts", "--alt-svc"},
    "wget": {"-o", "--output-file", "-a", "--append-output", "--save-cookies", "--rejected-log"},
}


def transfer_options(name, args):
    return split_options(args, "oTFdHXAbeEucxKmwYrztQUPDC" if name == "curl" else "OPoaietTwUQARDIX", TRANSFER_LOGS[name] | {
        "--output", "--output-document", "--output-dir", "--directory-prefix", "--upload-file", "--data", "--data-ascii",
        "--data-binary", "--data-urlencode", "--form", "--json", "--post-file", "--body-file", "--header", "--data-raw"})


def uploads_file(name, args):
    for key, value in transfer_options(name, args):
        if name == "wget":
            if key in ("--post-file", "--body-file"):
                return True
        elif key in ("-T", "--upload-file") or (key == "--data-urlencode" and "@" in value.partition("=")[0]):
            return True
        elif key in {"-F", "-d", "--form", "--data", "--data-ascii", "--data-binary", "--data-urlencode", "--json"}:
            if value.startswith("@") or re.search(r"=[@<]", value):
                return True
    return False


def downloads(name, args):
    output = ("-o", "--output") if name == "curl" else ("-O", "--output-document")
    outputs, urls, directory = [], [], ""
    remote = False
    for key, value in transfer_options(name, args):
        if key in TRANSFER_LOGS[name]:
            if value != "-":
                yield value
        elif key in output:
            outputs.append(value)
        elif key in (("--output-dir",) if name == "curl" else ("-P", "--directory-prefix")):
            directory = value
        elif name == "curl" and key in ("-O", "--remote-name"):
            remote = True
        elif not key:
            urls.append(value)
    if directory:
        yield directory
    for output in outputs:
        if output != "-":
            yield os.path.join(directory, output) if name == "curl" else output
    if remote or (name == "wget" and not outputs):
        for url in urls:
            leaf = os.path.basename(re.split(r"[?#]", url)[0])
            yield os.path.join(directory, leaf or "index.html")


def launch(args, cwd, cfg, depth):
    args = list(args)
    while args and args[0].startswith("-"):
        opt = args.pop(0)
        if opt == "--":
            break
        if opt in ("-c", "--call") or opt.startswith(("--call=", "-c")):
            script = (args.pop(0) if args else "") if opt in ("-c", "--call") else opt.partition("=")[2] or opt[2:]
            return check_shell(script.replace(LITERAL, "$"), cwd, cfg, depth + 1)
        if opt in ("-p", "--package", "--registry", "--cache", "--filter", "-F", "--workspace", "-w",
                   "--dir", "-C", "--cwd", "--prefix", "--shell", "--userconfig", "--reporter", "--loglevel",
                   "--include", "--exclude", "--from", "--jobs", "-j") and args:
            value = args.pop(0)
            if opt in ("-C", "--dir", "--cwd", "--prefix"):
                cwd = os.path.join(cwd, value)
        elif opt.startswith(("--dir=", "--cwd=", "--prefix=", "-C")):
            cwd = os.path.join(cwd, opt[2:] if opt.startswith("-C") else opt.partition("=")[2])
    nested, where = strip_wrappers(args, cwd, cfg)
    return inspect_words(nested, where, cfg, depth + 1)


def shell_operand(args):
    command = False
    args = iter(args)
    for arg in args:
        if arg == "--":
            return next(args, "") if command else ""
        if not arg.startswith(("-", "+")) or arg == "-":
            return arg if command else ""
        if arg in ("--rcfile", "--init-file"):
            next(args, None)
        elif not arg.startswith("--"):
            command |= arg.startswith("-") and "c" in arg
            for flag in arg[1:]:
                if flag in "oO":
                    next(args, None)
    return ""


MAX_FIND_LEVELS = 64
FIND_PATTERNS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex"}
FIND_VALUES = set("""-amin -anewer -atime -cmin -cnewer -ctime -fstype -gid -group -ilname -inum -links -lname -maxdepth -mindepth
    -mmin -mtime -newer -perm -printf -regextype -samefile -size -type -uid -used -user -xtype -context -files0-from""".split())


def find_expression(args):
    """Return starting paths, actions with their limits, expression tree and global options.

    Only patterns that must match before the action count as limits: not negated ones, nor those of another -o branch.
    """
    args = list(args)
    while args and (args[0] in ("-L", "-H", "-P", "-D") or args[0].startswith("-O")):
        args = args[2 if args[0] == "-D" else 1:]
    count = next((i for i, a in enumerate(args) if a.startswith("-") or a in ("!", "(", ")", ",")), len(args))
    starts, actions = args[:count] or ["."], []
    defaults = {"-mindepth": 0, "-maxdepth": sys.maxsize}
    options = defaults.copy()
    tokens = []
    it = iter(args[count:])
    for arg in it:
        value, command = "", None
        if arg in ("-exec", "-execdir", "-ok", "-okdir"):
            command = []
            for word in it:
                if word == ";" or (word == "+" and command[-1:] == ["{}"]):
                    break
                command.append(word)
            else:
                raise ValueError("unfinished find command")
            value = word
        elif arg in ("-fprint", "-fprint0", "-fls", "-fprintf"):
            command = [next(it, "$")]
            if arg == "-fprintf":
                next(it, None)
        elif arg == "-delete":
            command = []
        elif arg in FIND_PATTERNS | FIND_VALUES or re.fullmatch(r"-newer[aBcm][aBcmt]", arg):
            value = next(it, "")
        if arg in ("-mindepth", "-maxdepth"):
            unknown = "$" in value or "`" in value
            if not unknown and not re.fullmatch("[0-9]+", value):
                raise ValueError("invalid depth")
            options[arg] = defaults[arg] if unknown else int(value)
            if arg == "-mindepth":
                options["unknown_min"] = unknown
        if arg in ("-depth", "-d", "-delete"):
            options["-depth"] = True
        if arg == "-regextype":
            options[arg] = True
        tokens.append((arg, value, len(tokens)))
        if command is not None:
            actions.append((arg, command, len(tokens) - 1))

    # Keep the patterns required on entry to each action. An alternative limits
    # later actions only when every branch has a pattern.
    tokens.reverse()

    def expression(level, outer):
        if level == 3:
            if not tokens:
                raise ValueError("missing find test")
            node = tokens.pop()
            if node[0] == "(":
                tree, limits = expression(0, outer)
                if not tokens or tokens.pop()[0] != ")":
                    raise ValueError("unclosed find group")
                return tree, limits
            if node[0] in ("!", "-not"):
                if tokens and tokens[-1][0] in ("!", "-not"):  # two negations cancel each other
                    tokens.pop()
                    return expression(3, outer)
                return ("!", [expression(3, outer)[0]]), []
            if node[0] in (")", ",", "-o", "-or", "-a", "-and"):
                raise ValueError("missing find operand")
            required[node[2]] = outer
            return node, [node[:2]] if node[0] in FIND_PATTERNS or node[0] == "-empty" else []
        op = (",", "-o", "-a")[level]
        children, limits, unrestricted, bare = [], [], False, False
        while True:
            child, patterns = expression(level + 1, outer + limits if level == 2 else outer)
            children.append(child)
            limits.extend(patterns)
            bare = bare or not patterns
            following = tokens[-1][0] if tokens else ")"
            if level == 1 and (len(children) > 1 or following in ("-o", "-or")):
                if not all(any(find_limit(start, kind, find_pattern(kind, p)) is not None for kind, p in patterns) for start in starts):
                    unrestricted = True
            if following in ((op,), ("-o", "-or"), ("-a", "-and"))[level]:
                tokens.pop()
            elif level != 2 or following in (")", ",", "-o", "-or"):
                break
        if (level == 0 and len(children) > 1) or (level == 1 and unrestricted):
            # They limit nothing, but a protected name among them is still checked.
            limits = [] if bare else [("-any" + kind.replace("-any", ""), p) for kind, p in limits]
        return (children[0] if len(children) == 1 else (op, children)), limits

    required = {}
    tree = expression(0, [])[0] if tokens else ("-true", "", -1)
    if tokens:
        raise ValueError("unexpected find group")
    return starts, [(arg, cmd, [] if arg.startswith("-f") else required[i], i) for arg, cmd, i in actions], tree, options


def find_limit(start, kind, pattern):
    """The pattern below start, or None when it matches anything."""
    if kind.startswith("-any"):
        return None
    if kind == "-empty":
        return "x"
    name = kind in ("-name", "-iname")
    below = pattern[len(start):] if not name and pattern.startswith(start) else pattern
    if not re.search(r"[^\W_]" if "regex" in kind else r"[^./*?\\]", re.sub(r"\[[^\]]*\]|\\\w", "", below)):
        return None
    return below


def find_samples(start, patterns):
    """Paths below start that stand for what the patterns match. Without a real pattern: start itself, and True."""
    samples, everything = [], True
    for kind, pattern in patterns:
        below = find_limit(start, kind.replace("-any", ""), pattern)
        if below is None:
            continue
        everything = everything and kind.startswith("-any")
        below = below.lstrip("/")
        samples.extend(os.path.join(start, re.sub(r"\[[^\]]*\]|[*?]", fill, below).lstrip("/")) for fill in ("x", ""))
        samples.extend(os.path.join(start, d) for d in sorted(SECRET_DIRS) if glob_match(d, below.lower()))
    return samples + [start] * everything, everything


def find_pattern(kind, pattern):
    """A find pattern as a glob. A regex is reduced to its literal text and wildcards."""
    kind = kind.replace("-any", "")
    if "regex" in kind:
        pattern = pattern.replace(LITERAL, "$").lstrip("^").rstrip("$").replace(".*", "*").replace("\\", "")
    return pattern.lower() if kind.startswith("-i") else pattern


def find_test(kind, value, path, filetype, contents, options):
    if kind == "-false":
        return False
    if kind in ("-true", "-xdev", "-mount", "-noleaf", "-daystart", "-follow"):
        return True
    if kind == "-type" and filetype:
        return filetype in value.split(",")
    if kind in ("-mindepth", "-maxdepth", "-depth", "-d", "-regextype", "-print", "-prune"):
        return True
    if kind in ("-exec", "-execdir") and value == "+":
        return True
    if kind not in FIND_PATTERNS or "$" in value or "`" in value or ("regex" not in kind and "\\" in value):
        return None
    path, value = path.replace(LITERAL, "$"), value.replace(LITERAL, "$")
    if kind.startswith("-i"):
        path, value = path.lower(), value.lower()
    if kind in ("-name", "-iname"):
        if contents:
            return True if re.fullmatch(r"\*+", value) else None
        return glob_match(os.path.basename(path.rstrip("/")), value)
    if "regex" in kind:
        atom = r"[^\\^$*+?(){}|\[\]]|\\[.\\*\[\]^$-]|\[[^\]\\]+\]"
        if "-regextype" in options or not re.fullmatch(r"\^?(?:(?:" + atom + r")\*?)*\$?", value):
            return None
        try:
            match = re.compile(value, re.S).fullmatch
        except re.error:
            return None
    else:
        def match(p):
            return glob_match(p, value)
    if not contents:
        return bool(match(path))
    # Contents can have any name. All of them match when a final wildcard covers whatever follows the folder,
    # and none does when the literal start of a glob leads elsewhere. The rest stays unknown.
    below = os.path.join(path, "")
    if "regex" in kind:
        value = value[:-1] if value.endswith("$") else value
        return True if value.endswith(".*") and not value.endswith("\\.*") and match(below) else None
    if value.endswith("*") and match(below):
        return True
    literal = re.split(r"[*?\[]", value, maxsplit=1)[0]
    return None if literal.startswith(below) or (literal != value and below.startswith(literal)) else False


def find_reaches(tree, options, action, start, relative, folder_depth, filetype):
    """Track both possible results and whether -prune ran on each route."""
    def evaluate(node):
        nonlocal reached
        op, args = node[:2]
        if op == "!":
            return {(not result, cut) for result, cut in evaluate(args[0])}
        if op in (",", "-o", "-a"):
            outcomes = {(op == "-a", False)}
            for child in args:
                run = {(r, c) for r, c in outcomes if op == "," or r == (op == "-a")}
                if not run:
                    break
                outcomes = (outcomes - run) | {(r, c or prior) for r, c in evaluate(child) for _, prior in run}
            if op == ",":
                return {(r, cut) for _, cut in outcomes for r in (True, False)}
            return outcomes
        if node[2] == action:
            reached = True
        result = find_test(op, args, path, kind, contents, options)
        return {(r, op == "-prune") for r in ((True, False) if result is None else (result,))}

    if options["-mindepth"] > options["-maxdepth"]:
        return False
    if options["-mindepth"] > folder_depth + MAX_FIND_LEVELS:  # assume any action can reach deeper contents
        return len(relative) > folder_depth
    if not options["-mindepth"] <= len(relative) <= options["-maxdepth"]:
        return False
    path = start
    for level in range(len(relative) + 1):
        contents = level > folder_depth
        if level and not contents:
            path = os.path.join(path, relative[level - 1])
        if level < options["-mindepth"]:
            continue
        kind = filetype if level == len(relative) else "d"
        reached = False
        outcomes = evaluate(tree)
        if level == len(relative):
            return reached
        if "-depth" not in options and not options.get("unknown_min") and all(cut for _, cut in outcomes):
            return False
    return False


def find_states(start, cfg):
    """State folders at the starting path and write roots below it."""
    for root in dict.fromkeys([start, *map(Path, cfg["write_roots"])]):
        if root != start and start not in root.parents:
            continue
        state = root / ".3brains"
        if os.path.islink(state):
            yield state
            continue
        for name in STATE_FILES:
            if os.path.lexists(state / name):
                yield state
                break


def inspect_find(args, cwd, cfg, depth):
    starts, actions, tree, options = find_expression(args)
    for action, command, patterns, index in actions:
        patterns = [(kind, find_pattern(kind, p)) for kind, p in patterns]
        if any(kind != "-empty" and sensitive(Path(p.lower()), action == "-delete") for kind, p in patterns):
            return "blocked find action on protected path"
        if action.startswith("-f"):
            denied = check_path(command[0], cwd, cfg, bash=True)
            if denied:
                return denied
            continue
        for start in starts:
            samples, everything = find_samples(start, patterns)
            if action == "-delete":
                denied = check_path(start, cwd, cfg, bash=True, deleting=everything)
                if denied:
                    return denied
                continue
            where = cwd
            if action in ("-execdir", "-okdir"):
                where = os.path.join(cwd, os.path.expanduser(start))
                samples = [os.path.join(cwd, os.path.expanduser(sample)) for sample in samples]
            base = Path(os.path.abspath(os.path.join(cwd, os.path.expanduser(start))))
            printed, states = os.path.expanduser(start), []
            if everything:
                folders = list(find_states(base, cfg))
                if os.path.lexists(base / ".git"):
                    folders.insert(0, base / ".git")
                for folder in folders:
                    mode = folder.lstat().st_mode
                    kind = "d" if stat.S_ISDIR(mode) else "f" if stat.S_ISREG(mode) else None
                    folder_depth = len(folder.relative_to(base).parts)
                    probes = [("", kind)]
                    if kind != "f":
                        # Contents can be of any type, symlinks included.
                        probes.extend([("hooks", None), ("hooks/pre-commit", None)])
                        levels = max(3, options["-mindepth"] - folder_depth)
                        if folder_depth + levels <= options["-maxdepth"]:
                            deep = "a/" * (min(levels, MAX_FIND_LEVELS) - 1)
                            probes.append((deep + "b", None))
                    for suffix, filetype in probes:
                        probe = folder / suffix
                        if find_reaches(tree, options, index, printed, probe.relative_to(base).parts, folder_depth, filetype):
                            if folder.name == ".3brains":
                                probe = folder if not suffix else folder / "guard.json"
                                states.append(str(probe))
                            samples.append(str(probe))
                            if suffix:
                                break
            for sample in samples:
                spend()
                nested, folder = strip_wrappers([word.replace("{}", sample) for word in command], where, cfg)
                if everything and nested and os.path.basename(nested[0]) in ("rm", "unlink"):
                    nested = ["rm", "-r", *nested[1:]]  # it reaches every file below, as -delete does
                denied = inspect_words(nested, folder, cfg, depth + 1)
                if denied:
                    if sample in states and denied.startswith("blocked write to protected path"):
                        return denied + ". Add -not -path '*/.3brains/*' before the action."
                    return denied
    return None


def inspect_words(words, cwd, cfg, depth, state=None):
    if not words:
        return None
    if depth > MAX_DEPTH:
        return "command nesting too deep"
    name, args = os.path.basename(words[0]), words[1:]
    if name == "git":
        label = git_block(args, cwd, cfg, depth)
        if label:
            return f"blocked {label}. Ask the user for explicit authorization."
    elif name == "gh" and not gh_read(args):
        return "blocked GitHub mutation. Ask the user for explicit authorization."
    elif name in SHELLS or name == "eval":
        scripts = [" ".join(args[1:] if args[:1] == ["--"] else args)] if name == "eval" else [
            shell_operand(args)]
        for script in scripts:
            denied = check_shell(script.replace(LITERAL, "$"), cwd, cfg, depth + 1, state if name == "eval" else None)
            if denied:
                return denied
    elif name == "find":
        denied = inspect_find(args, cwd, cfg, depth)
        if denied:
            return denied
    else:
        if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name) and args[:2] == ["-m", "twine"]:
            name, args = "twine", args[2:]
        # Existing deploy/publish rules, applied to the executable and subcommand only.
        values = {"pnpm": {"--filter", "-F", "-C", "--dir", "--reporter", "--loglevel"}, "yarn": {"--cwd", "--include", "--exclude", "--from", "-j", "--jobs"},
                  "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "--server", "--user", "--cluster"},
                  "helm": {"-n", "--namespace", "--kube-context", "--kubeconfig"},
                  "docker": {"-H", "--host", "--context", "--config"},
                  "npm": {"--prefix", "--registry", "-w", "--workspace"}, "systemctl": {"-H", "--host", "-M", "--machine"}}
        if name in ("npx", "pnpx", "bunx"):
            return launch(args, cwd, cfg, depth)
        pos = operands(args, values.get(name, ()))
        if name in ("pnpm", "yarn", "npm"):
            prefix = []
            rest = list(args)
            while rest:
                arg = rest.pop(0)
                if arg == "--":
                    continue
                if arg.startswith("-"):
                    prefix.append(arg)
                    if arg in values[name] | {"--dir", "--cwd"} and rest:
                        prefix.append(rest.pop(0))
                elif name == "yarn" and arg in ("workspace", "workspaces") and rest:
                    rest.pop(0)
                elif arg in ("exec", "dlx", "x"):
                    return launch(prefix + rest, cwd, cfg, depth)
                else:
                    break
        if name == "yarn" and pos[:2] == ["workspaces", "foreach"]:
            pos = pos[2:]
        if name == "yarn" and pos[:1] == ["workspace"]:
            pos = pos[2:]
        if name == "yarn" and pos[:1] == ["npm"]:
            pos = pos[1:]
        rx, label, _ = DEPLOY
        if rx.match(" ".join([name, *pos[:1]])) or (name in ("pnpm", "yarn") and pos[:1] == ["publish"]):
            return f"blocked {label}. Ask the user for explicit authorization."
    for source in read_targets(name, args):
        denied = check_path(source, cwd, cfg, True, read=True)
        if denied:
            return denied
    if name in ("scp", "rsync"):
        pos = operands(args, TRANSFER_VALUES[name])
        if len(pos) > 1 and is_remote(pos[-1]):
            return "blocked upload to a remote host"
    targets = write_targets(name, args, cwd, cfg.get("dots"))
    if name in ("curl", "wget"):
        if uploads_file(name, args):
            return "blocked file upload"
        targets.extend(downloads(name, args))
    deleting = name == "rm" and (short_flag(args, "r") or short_flag(args, "R") or "--recursive" in args)
    if name == "rsync" and any(a.startswith("--del") for a in args):
        deleting = True
    if targets and name in ("patch", "git") and any(STDIN in a for a in args):
        return UNKNOWN
    for target in targets:
        denied = check_path(target, cwd, cfg, bash=True, deleting=deleting or isinstance(target, Removed), mkdir=name == "mkdir")
        if denied:
            return denied
    return None


def piped_text(name, args):
    """Literal text from common echo and printf forms feeding a shell."""
    if name == "echo":
        while args and re.fullmatch(r"-[neE]+", args[0]):
            args = args[1:]
        return " ".join(args)
    if name == "printf" and args:
        if args[0] == "--":
            args = args[1:]
        if not args:
            return ""
        fmt = args[0].replace(r"\n", "\n").replace(r"\t", "\t")
        values = args[1:]
        # printf repeats its format when more arguments remain.
        count = sum(m.group() != "%%" for m in re.finditer(r"%%|%[sb]", fmt))
        if not count:
            return fmt.replace("%%", "%")
        text = []
        for i in range(0, max(1, len(values)), count):
            chunk = iter(values[i:i + count])
            text.append(re.sub(r"%%|%[sb]", lambda m: "%" if m.group() == "%%" else next(chunk, ""), fmt))
        return "".join(text)
    return ""


def temporary(match, cwd):
    """The path a $(mktemp ...) stands for. Its own arguments are inspected with the nested command."""
    args = shlex.split(match[1].translate(UNPROTECTED))
    template = operands(args, {"-p", "--suffix"})[:1] or ["b3-temp"]
    folder = [value for value in option_values(args, "p", "--tmpdir") if value != "$"]
    if not folder and (template == ["b3-temp"] or short_flag(args, "t") or "--tmpdir" in args):
        folder = [tempfile.gettempdir()]
    return os.path.join(cwd, *folder[-1:], template[0])


def shell_options(text, cfg):
    if not cfg["dots"] and DOTS.search(text):
        cfg["dots"] = cfg["retry"] = True
    if not cfg["git_unknown"] and GIT_TAINT.search(text):
        cfg["git_unknown"] = cfg["retry"] = True


def computed_options(words, cfg):
    """An option of shopt, setopt or a shell that is only known after expansion may turn on hidden matches."""
    previous, seen = "", ""
    for word in words:
        name = os.path.basename(word)
        if seen and re.search(r"[{$`*?\[]", word) and (seen != "shell" or re.fullmatch(r"[-+]\w*[oO]", previous)):
            if not cfg["dots"]:
                cfg["dots"] = cfg["retry"] = True
            return
        seen = "option" if name in ("shopt", "setopt") else seen or ("shell" if name in SHELLS else "")
        previous = word


def toplevel(cwd):
    if "$" in str(cwd) or not os.path.isabs(cwd):
        return None
    try:
        result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, timeout=2,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return None
    path = result.stdout[:-1] if result.stdout.endswith("\n") else result.stdout
    if not result.returncode and os.path.isabs(path) and "\n" not in path and os.path.isdir(path):
        return path


def tracked_names(cwd, specs):
    argv = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "ls-files", "-z", "--cached", "--", *specs]
    data = bytearray()
    deadline = time.monotonic() + 2
    with subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                    raise Denied(UNKNOWN)
                chunk = os.read(proc.stdout.fileno(), 16384)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > 262144 or data.count(0) > 500:
                    raise Denied(UNKNOWN)
            if proc.wait(timeout=max(0, deadline - time.monotonic())) or not data.endswith(b"\0"):
                raise Denied(UNKNOWN)
        except subprocess.TimeoutExpired:
            raise Denied(UNKNOWN) from None
        finally:
            if proc.poll() is None:
                proc.kill()
    return os.fsdecode(bytes(data[:-1])).split("\0")


def xargs_write(cmd, cwd, cfg):
    """Prove both the producer and consumer before replacing the unknown stdin operand."""
    if "\n" in cmd or "#" in cmd or "\x01" in cmd or "\x02" in cmd:
        return
    tokens, _ = lex_line(cmd, 0)
    parts = command_parts(tokens)
    if len(parts) != 2 or parts[0][1] != "|" or parts[1][1]:
        return
    source, dest = parts[0][0], parts[1][0]
    if any(op or scripts or "$" in word or "`" in word or ASSIGNMENT.match(word)
           or re.search(r"[*?\[{}~]", getattr(word, "mask", word))
           for word, op, scripts, _ in source + dest):
        return
    left, right = [[t[0] for t in side] for side in (source, dest)]
    if left[:2] != ["git", "ls-files"] or right[:1] != ["xargs"]:
        return
    if any(t[3] for t in source[:2] + dest[:1]):
        return
    specs = left[2:]
    nul = False
    while specs and specs[0] in ("-z", "-c", "--cached"):
        nul |= specs.pop(0) == "-z"
    if specs[:1] == ["--"]:
        specs.pop(0)
    if any(not a or a.startswith(("-", ":")) for a in specs):
        return
    rest = right[1:]
    null_input = False
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag in ("-0", "--null"):
            null_input = True
        elif flag == "-n" and rest and re.fullmatch("[1-9][0-9]*", rest[0]):
            rest.pop(0)
        elif flag not in ("-r", "--no-run-if-empty") and not re.fullmatch("--max-args=[1-9][0-9]*", flag):
            return
    if not rest or rest[0] not in ("rm", "touch", "chmod", "sed") or dest[len(right) - len(rest)][3]:
        return
    name, args = rest[0], rest[1:]
    if nul != null_input or cfg["git_unknown"] or not os.path.isabs(cwd) or "$" in str(cwd) or any(
            k.startswith("GIT_") and ("PATHSPEC" in k or "EXEC" in k) for k in os.environ):
        return
    if name == "sed":
        if args[:1] not in (["-i"], ["--in-place"]):
            return
        args = args[1:]
        if args[:1] == ["-e"]:
            args = args[1:]
        if not args or not SUBSTITUTION.fullmatch(args[0]) or any(a.startswith("-") for a in args):
            raise Denied(UNKNOWN)
    elif name == "chmod":
        if not args or not re.fullmatch(r"[0-7]+|[ugoa]*[+=-][rwxXstugo]+", args[0]):
            raise Denied(UNKNOWN)
    else:
        flags = {"-f", "-r", "-R", "-rf", "-fr", "--force", "--recursive"} if name == "rm" else {"-a", "-m", "-c"}
        for a in args:
            if a == "--":
                break
            if a.startswith("-") and a not in flags:
                return
    denied = inspect_words(left, cwd, cfg, 0)
    if denied:
        raise Denied(denied)
    for filename in tracked_names(cwd, [a.replace(LITERAL, "$") for a in specs]):
        if (not filename or filename.startswith(("-", "~")) or LITERAL in filename or
                not nul and (not filename.isascii() or not filename.isprintable() or set(filename) & set(" \x22\x27\x5c"))):
            raise Denied(UNKNOWN)
        item = Quoted(filename.replace("$", LITERAL))
        item.mask = item.translate(PROTECTED)
        rest.append(item)
    denied = inspect_words(rest, cwd, cfg, 0)
    if denied:
        raise Denied(denied)
    return True


def parse_shell(cmd, cwd, cfg, depth, state=None):
    if not depth and state is None and "xargs" in cmd and xargs_write(cmd, cwd, cfg):
        return None
    if state is None:
        state = dict(cwd=cwd, previous=None, stack=[], variables=dict(os.environ), hidden=False)
    cwd, previous, stack = state["cwd"], state["previous"], state["stack"]
    variables, saved_vars = state["variables"], []
    hidden = state["hidden"]  # unseen assignments make a ${NAME:-default} unsure
    conditional = False
    i, case_patterns, array = 0, [], False
    # Open groups as [closing word, folders to restore, commands seen inside]: a group's output can feed a shell.
    groups = []

    def close(word, pipeline):
        """Close the innermost group ended by word; its commands join the pipeline. Return its saved folders or None."""
        if not any(g[0] == word for g in groups):
            return None
        while True:
            closer, saved, seen = groups.pop()
            pipeline[:0] = seen
            if closer == word:
                return saved

    while i < len(cmd):
        tokens, i = lex_line(cmd, i)
        while i < len(cmd) and tokens and tokens[-1][1] and tokens[-1][0] in ("|", "|&", "&&", "||"):
            more, i = lex_line(cmd, i)
            tokens.extend(more)
        parts = command_parts(tokens)
        heredocs, pipeline = [], []
        for index, (part, separator) in enumerate(parts):
            for _, _, scripts, _ in part:
                for script in scripts:
                    denied = check_shell(script, cwd, cfg, depth + 1)
                    if denied:
                        return denied
            if array:
                if separator == ")":
                    array = False
                continue
            # Reserved words only have meaning at the start of a command.
            while part and not part[0][1] and not part[0][3]:
                word = part[0][0]
                if word == "time":  # the keyword form; time as a wrapper is handled with the others
                    skip = 2 if len(part) > 1 and part[1][0] == "-p" else 1
                    if len(part) == skip or part[skip][1] or part[skip][3] or part[skip][0] not in RESERVED:
                        break
                    part = part[skip:]
                    continue
                if word not in RESERVED:
                    break
                part = part[1:]
                if word == "coproc" and len(part) > 1 and part[1][0] in BLOCKS:
                    part = part[1:]  # coprocess name
                if word in BLOCKS:
                    groups.append((BLOCKS[word], None, []))
                elif word in BLOCKS.values():
                    close(word, pipeline)
            first = part[0][0] if part and not part[0][1] and not part[0][3] else ""
            if first == "esac" and case_patterns:
                case_patterns.pop()
                part = part[1:]
            elif first == "case":
                if not (len(part) > 3 and part[3][0] == "esac" and not part[3][3]):
                    case_patterns.append(True)
                part = []
            if case_patterns and case_patterns[-1]:
                if separator == ")":
                    case_patterns[-1] = False
                continue
            if first in ("for", "select"):
                if len(part) > 1:
                    key = part[1][0]
                    variables[key] = "$" + key
                part = []
            elif first == "function":
                part = part[2:]
                if part and part[0][0] == "{" and not part[0][3]:
                    part = part[1:]
                    groups.append(("}", None, []))
            if separator == "(":
                if part and not part[-1][1] and part[-1][0].endswith("=") and ASSIGNMENT.match(part[-1][0]):
                    array = True
                    part = part[:-1]
                elif len(part) == 1 and not part[0][1] and parts[index + 1] == ([], ")"):
                    part = []  # function name, not an invocation
                if not array:
                    saved_vars.append(variables.copy())
                    groups.append((")", (cwd, previous, list(stack)), []))

            size = 0

            def expand(match):
                nonlocal size
                key = match[1] or match[3]
                result = cwd if key == "PWD" else previous or match[0] if key == "OLDPWD" else variables.get(key, match[0])
                if match[2] is not None and not hidden and (not result or result == match[0]):
                    result = match[2]
                size += len(result)
                if size > 262144:
                    raise ValueError("expansion too large")
                return result

            def expand_mask(mask):
                # inside quotes the value of a variable is not expanded again
                mask = re.sub(r"\ue001(\ue014[^\ue014\ue015]*\ue015|\w+)", lambda m: VARIABLE.sub(
                    lambda v: expand(v).replace("$", "\ue001").translate(PROTECTED), "$" + m[1].translate(UNPROTECTED)), mask)
                return VARIABLE.sub(expand, mask).replace("\ue001", "$")

            root = None
            expanded = []
            limit = None if depth else cfg["inert"].get((i, index))
            for offset, (value, op, scripts, quoted) in enumerate(part):
                if not op:
                    mask = value.mask if quoted else ""
                    if scripts and not hidden and not cfg["git_unknown"] and TOPLEVEL.search(value):
                        root = root or toplevel(cwd)
                        if root:
                            mask = TOPLEVEL.sub(lambda m: root.translate(PROTECTED), mask)
                            value = TOPLEVEL.sub(lambda m: root, value)
                    value = MKTEMP.sub(lambda m: temporary(m, cwd), VARIABLE.sub(expand, value))
                    if limit is None or offset < limit:
                        shell_options(value, cfg)
                    if quoted:
                        value = Quoted(value)
                        value.mask = MKTEMP.sub(lambda m: temporary(m, cwd), expand_mask(mask))
                expanded.append((value, op, scripts, quoted))
            words, targets, inputs, docs, here_strings = redirects(expanded)
            computed_options(words[:limit], cfg)
            for source in inputs:
                denied = check_path(source, cwd, cfg, True, read=True)
                if denied:
                    return denied
            uncertain = conditional or case_patterns or any(g[0] != ")" for g in groups)
            assignments = words[1:] if words[:1] in (["export"], ["local"], ["readonly"]) else words
            if assignments and all(ASSIGNMENT.match(a) for a in assignments):
                for assignment in assignments:
                    key, value = assignment.split("=", 1)
                    variables[key] = "$" + key if uncertain else value
            conditional = separator in ("||", "|", "|&", "&") or (conditional and separator == "&&")

            here = list(words)  # these keep eval in this shell; env, sudo and the like start a new process
            while here and (here[0] in ("command", "builtin", "time", "-p", "--") or ASSIGNMENT.match(here[0])):
                here.pop(0)
            direct_eval = here[:1] == ["eval"]
            words, command_cwd = strip_wrappers(words, cwd, cfg)
            name = os.path.basename(words[0]) if words else ""
            args = words[1:]
            if name:
                pipeline.append((name, args))
            heredocs.extend((delimiter, tabs, quoted, pipeline, command_cwd) for delimiter, tabs, quoted in docs)
            if name in SHELLS:
                for source, source_args in pipeline[:-1]:
                    if source in ("curl", "wget"):
                        return "blocked remote code piped to shell"
                    if source in ("echo", "printf"):
                        denied = check_shell(piped_text(source, source_args).replace(LITERAL, "$"), command_cwd, cfg, depth + 1)
                        if denied:
                            return denied
                for script in here_strings:
                    denied = check_shell(script.replace(LITERAL, "$"), command_cwd, cfg, depth + 1)
                    if denied:
                        return denied
            if separator not in ("|", "|&", "(", ")"):
                if groups:
                    groups[-1][2].extend(pipeline)
                pipeline = []
            child = None
            if direct_eval and all("$" not in arg and "`" not in arg for arg in args):
                child = dict(cwd=cwd, previous=previous, stack=list(stack), variables=variables.copy(), hidden=hidden)
            denied = inspect_words(words, command_cwd, cfg, depth, child)
            if denied:
                return denied
            for target in targets:
                denied = check_path(target, command_cwd, cfg, bash=True)
                if denied:
                    return denied
            if name in ("source", ".", "eval", "declare", "typeset", "mapfile", "readarray", "getopts"):
                hidden = True
                cfg["git_unknown"] = True
            if child is not None and separator not in ("|", "|&", "&"):
                if uncertain:
                    if child["cwd"] != cwd:
                        cwd = "$UNKNOWN"
                    if child["previous"] != previous:
                        previous = None
                    if child["stack"] != stack:
                        stack = []
                    for key in variables.keys() | child["variables"].keys():
                        if variables.get(key) != child["variables"].get(key):
                            variables[key] = "$" + key
                else:
                    cwd, previous, stack = child["cwd"], child["previous"], child["stack"]
                    variables = child["variables"]
            if name == "read":
                variables.update((key, "$" + key) for key in args if key.isidentifier())
            if name == "unset":
                for key in args:
                    variables.pop(key, None)
            if name in ("cd", "pushd", "popd"):
                pos = operands(args)
                target = pos[0] if pos else ""
                if name == "popd":
                    target = stack.pop() if stack and not args else "$UNKNOWN"
                elif name == "cd" and target == "-":
                    target = previous or "$UNKNOWN"
                elif name == "cd":
                    target = target or variables.get("HOME", "$UNKNOWN")
                elif not target or target.startswith("+") or len(args) > len(pos):
                    known = bool(stack) and not args
                    target = stack.pop() if known else "$UNKNOWN"
                    stack = stack + [command_cwd] if known else []
                else:
                    stack.append(command_cwd)
                previous = command_cwd
                cwd = "$UNKNOWN" if "`" in target else enter(command_cwd, target)
            if separator == ")":
                saved = close(")", pipeline)
                if saved_vars:
                    variables = saved_vars.pop()
                if saved is not None:
                    cwd, previous, stack = saved
            if separator in (";;", ";&", ";;&") and case_patterns:
                case_patterns[-1] = True
        for delimiter, tabs, quoted, pipe, doc_cwd in heredocs:
            body = []
            while i < len(cmd):
                end = cmd.find("\n", i)
                if end == -1:
                    end = len(cmd)
                line = cmd[i:end]
                i = min(end + 1, len(cmd))
                if (line.lstrip("\t") if tabs else line) == delimiter:
                    break
                body.append(line)
            else:
                raise ParseError("unterminated heredoc")
            body = "\n".join(body)
            scripts = [] if quoted else list(embedded_scripts(body))
            if any(name in SHELLS for name, _ in pipe):
                scripts.append(body)
            for script in scripts:
                denied = check_shell(script, doc_cwd, cfg, depth + 1)
                if denied:
                    return denied
    state.update(cwd=cwd, previous=previous, stack=stack, variables=variables, hidden=hidden)
    return None


class TimeoutErrorGuard(Exception):
    pass


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    ti = data.get("tool_input") or {}
    folders = [cwd, os.environ.get("CLAUDE_PROJECT_DIR")]
    if isinstance(ti, dict) and data.get("tool_name") != "Bash":
        target = ti.get("file_path") or ti.get("notebook_path") or ti.get("path")
        if isinstance(target, str):
            folders.append(os.path.dirname(os.path.abspath(os.path.join(cwd, target))))

    def expired(*_):
        raise TimeoutErrorGuard()

    # The hook does not block when it runs into its own 10 s limit, so the lookup counts too.
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, 7)
    cfg = None
    try:
        for folder in dict.fromkeys(filter(None, folders)):
            f = find_cfg(folder)
            cfg = load_cfg(f) if f else None
            if cfg:
                break
        else:
            return 0
        tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
        denied = None
        if tool == "Bash":
            cmd = ti.get("command", "")
            if not isinstance(cmd, str):
                raise TypeError("command must be a string")
            denied = check_shell(cmd, cwd, cfg)
        elif tool in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
            key = "notebook_path" if tool == "NotebookEdit" else "file_path"
            denied = check_path(ti.get(key), cwd, cfg)
        elif tool == "Read":
            denied = check_path(ti.get("file_path"), cwd, cfg, read=True)
        elif tool == "Grep":
            path = ti.get("path", cwd)
            denied = check_path(path, cwd, cfg, read=True)
            if not denied and "glob" in ti:
                for pattern in re.findall(r"(?:\{[^{}]*\}|[^,\s{}])+", ti["glob"]):
                    denied = check_path(pattern, os.path.join(cwd, path), cfg, read=True)
                    if denied:
                        break
    except TimeoutErrorGuard:
        denied = "inspection timed out"
    except Exception:
        denied = "could not inspect tool operation"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if denied:
        if cfg and cfg.get("unsafe"):
            denied += ". Guard state is unsafe. " + cfg.get("repair", "Run b3.py guard off or guard on to repair it.")
        sys.stderr.write(f"3brains guard: {denied}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
