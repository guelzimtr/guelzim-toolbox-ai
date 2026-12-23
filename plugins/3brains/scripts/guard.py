#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Tarik GUELZIM
"""PreToolUse safety net. Active with an unexpired guard, or unsafe guard state."""
import datetime as dt
import fnmatch
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

DENY_CMD = [
    (re.compile(r"\bgit\b[^;&|\n]*?\s(commit|cherry-pick|am|merge|rebase|revert)\b"), "git history change", True),
    (re.compile(r"\bgit\b[^;&|\n]*?\s(push|tag)\b"), "git push/tag", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\sreset\s+--(?:hard|merge|keep)\b"), "git reset", False),
    (re.compile(r"\bgit\b[^;&|\n]*?\sclean\s+-\w*f"), "git clean -f", False),
    (re.compile(r"\bgh\s+(pr\s+(create|merge)|release\s+create|repo\s+(create|delete)|workflow\s+run)\b"), "GitHub mutation", False),
    (re.compile(r"\b(kubectl\s+(apply|delete|replace|rollout)|helm\s+(install|upgrade|uninstall)|terraform\s+(apply|destroy)|"
                r"docker\s+push|npm\s+publish|twine\s+upload|cargo\s+publish|ansible-playbook|systemctl\s+(restart|stop|disable))\b"),
     "deploy/publish command", False),
    (re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(ba|z|da)?sh\b"), "remote code piped to shell", False),
]
SECRET_BASENAMES = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", "credentials*", "*.p12", "*.pfx", ".npmrc", ".pypirc"]
SECRET_DIRS = {".git", ".ssh", ".aws", ".gnupg"}
STATE_FILES = {"guard.json", "limits.json", "worktrees.json", ".lock"}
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


def find_cfg(cwd):
    p = Path(cwd).resolve()
    try:
        out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                             capture_output=True, text=True, timeout=5)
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


def protected(path):
    return (any(part in SECRET_DIRS for part in path.parts)
            or any(fnmatch.fnmatch(path.name, g) for g in SECRET_BASENAMES)
            or path.name == ".3brains"
            or (path.parent.name == ".3brains" and path.name in STATE_FILES))


def check_path(raw, cwd, cfg, bash=False):
    if not raw or (bash and ("$" in raw or "`" in raw)):
        return None
    joined = os.path.join(cwd, os.path.expanduser(raw))
    path = Path(os.path.abspath(joined))
    real = Path(os.path.realpath(joined))
    if protected(path) or protected(real):
        return f"blocked write to protected path {path}"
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


def lex_line(text, start):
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

    def command_position(extra=()):
        prefix = re.split(r"[();&|]", "".join(pieces))[-1].split()
        return all(word in RESERVED or word in extra for word in prefix)

    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            if i + 1 == len(text):
                raise ParseError("unterminated escape")
            if text[i + 1] != "\n":
                value = text[i + 1]
                if quote == '"' and value not in '$`"\\':
                    value = "\\" + value
                literal(value, quoted=True)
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
            literal(ch, quoted=True)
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
    lexer = shlex.shlex("".join(pieces), posix=True, punctuation_chars="();&|<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = []
    for token in lexer:
        if token in special_ops:
            tokens.append((special_ops[token], True, [], False))
        elif all(ch in "();&|<>" for ch in token):
            # shlex groups adjacent punctuation, even distinct operators.
            tokens.extend((op, True, [], False) for op in OPERATORS.findall(token))
        else:
            scripts = [script for key, script in nested if key in token]
            quoted = any(key in quoted_keys for key in re.findall(r"\x01\d+\x02", token))
            tokens.append((re.sub(r"\x01\d+\x02", lambda m: literals[m.group()], token), False, scripts, quoted))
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
    words, targets, heredocs, here_strings = [], [], [], []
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
        elif value in (">", ">>", ">|", "<>", "&>", "&>>", ">&"):
            if value != ">&" or not (target.isdigit() or target == "-"):
                targets.append(target)
    return words, targets, heredocs, here_strings


WRAPPER_VALUES = {
    "env": {"-u", "--unset", "-C", "--chdir"},
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-D", "--chdir",
             "-C", "--close-from", "-R", "--chroot", "-T", "--command-timeout"},
    "doas": {"-u", "-C"}, "command": set(), "exec": {"-a"}, "nohup": set(), "time": {"-o", "--output", "-f", "--format"},
}
# Prefix commands: (options taking a value, other options, arguments before the command)
PREFIXES = {
    "timeout": ({"-s", "--signal", "-k", "--kill-after"}, {"-v", "--verbose", "-f", "-p", "--foreground", "--preserve-status"}, 1),
    "nice": ({"-n", "--adjustment"}, set(), 0),
    "ionice": ({"-c", "--class", "-n", "--classdata"}, {"-t", "--ignore"}, 0),
    "xargs": ({"-a", "--arg-file", "-d", "--delimiter", "-E", "-I", "-L", "-n", "--max-args", "-P", "--max-procs",
               "-s", "--max-chars", "--process-slot-var"},
              {"-0", "--null", "-r", "--no-run-if-empty", "-t", "--verbose", "-p", "--interactive", "-x", "--exit", "-o", "--open-tty"}, 0),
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
           {"git", "gh", "kubectl", "helm", "terraform", "docker", "npm", "twine", "cargo",
            "ansible-playbook", "systemctl", "curl", "wget", "eval", "find", "echo", "printf", "cd",
            "tee", "cp", "mv", "ln", "install", "rm", "unlink", "truncate", "touch", "dd", "sed"})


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
    """The command a prefix such as timeout starts.

    The word at the command position counts only when it is a known command. Otherwise (unknown option,
    unexpanded variable, another launcher) search for a guarded name anywhere in the arguments.
    """
    valued, flags, count = PREFIXES[name]
    rest, known = prefix_options(args, valued, flags)
    if known and name in RUNNERS:
        if rest and rest[0] != "run" and not any(ch in rest[0] for ch in "$`"):
            return []
        rest, known = prefix_options(rest[1:], valued, flags)
    if known:
        rest = rest[count:]
        if name == "flock" and len(rest) > 1 and rest[0] in ("-c", "--command"):
            return ["sh", "-c", rest[1]]
        if rest and (guarded_name(rest[0]) or os.path.basename(rest[0]) in READERS):
            return rest
    for i, arg in enumerate(args):
        if guarded_name(arg):
            return args[i:]
        if name == "flock" and arg in ("-c", "--command") and i + 1 < len(args):
            return ["sh", "-c", args[i + 1]]
    return []


def strip_wrappers(words, cwd):
    """Peel off simple command wrappers and their common options."""
    args = list(words)
    while args:
        if ASSIGNMENT.match(args[0]):
            args.pop(0)
            continue
        name = os.path.basename(args[0])
        if name in PREFIXES:
            args = prefixed_command(name, args[1:])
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
            if name == "env" and (opt in ("-S", "--split-string") or opt.startswith("--split-string=")):
                if "=" not in opt and not args:
                    raise ParseError("missing env split string")
                value = opt.split("=", 1)[1] if "=" in opt else args.pop(0)
                try:
                    args = shlex.split(value) + args
                except ValueError as e:
                    raise ParseError(str(e)) from e
                break
            if opt in WRAPPER_VALUES[name] and args:
                value = args.pop(0)
                if opt in ("-C", "--chdir", "-D") and name in ("env", "sudo"):
                    cwd = os.path.abspath(os.path.join(cwd, value))
            elif opt.startswith("--chdir="):
                cwd = os.path.abspath(os.path.join(cwd, opt.split("=", 1)[1]))
    return args, cwd


def git_command(args, cwd):
    args = list(args)
    while args and args[0].startswith("-"):
        opt = args.pop(0)
        if opt == "--":
            break
        if opt == "-C" and args:
            cwd = os.path.abspath(os.path.join(cwd, args.pop(0)))
        elif opt.startswith("-C") and len(opt) > 2:
            cwd = os.path.abspath(os.path.join(cwd, opt[2:]))
        elif opt in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix") and args:
            args.pop(0)
    return args, cwd


def short_flag(args, flag):
    return any(a.startswith("-") and not a.startswith("--") and flag in a[1:] for a in args)


def git_block(args, cwd, cfg):
    args, cwd = git_command(args, cwd)
    if not args:
        return None
    sub, rest = args[0], args[1:]
    if sub in {"commit", "cherry-pick", "am", "merge", "rebase", "revert"} and not cfg["allow_commit"]:
        return f"git {sub}"
    if sub == "push":
        return "git push"
    if sub == "tag":
        listing = {"--list", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at"}
        options = rest[:rest.index("--")] if "--" in rest else rest
        if any(a in ("--delete", "--force", "--annotate", "--sign", "--local-user", "--message", "--file") for a in options) or any(
                short_flag(options, flag) for flag in "dfasumF"):
            return "git tag creation/deletion"
        if rest and not (short_flag(options, "l") or short_flag(options, "v") or "--verify" in options
                         or any(a.split("=", 1)[0] in listing or a.startswith("-n") for a in options)
                         or not operands(rest, {"--sort", "--format"})):
            return "git tag creation/deletion"
    if sub == "reset" and any(a in ("--hard", "--merge", "--keep") for a in rest):
        return "git reset discards changes"
    if sub == "clean" and ("--force" in rest or short_flag(rest, "f")):
        return "git clean -f"
    if sub == "restore":
        staged = "--staged" in rest or any(re.fullmatch(r"-[Sp]*S[Sp]*", a) for a in rest)
        if not (staged and "--worktree" not in rest and not short_flag(rest, "W")):
            return "git restore discards changes"
    if sub == "switch" and ("--force" in rest or "--discard-changes" in rest or "--force-create" in rest or short_flag(rest, "f") or short_flag(rest, "C")):
        return "git switch discards changes"
    if sub == "stash" and (not rest or rest[0] not in ("list", "show")):
        return "git stash"
    if sub == "worktree" and rest and rest[0] == "remove" and ("--force" in rest or short_flag(rest[1:], "f")):
        return "git worktree remove --force"
    if sub == "checkout":
        if (any(a in ("--", ".", "--force", "--patch", "--ours", "--theirs", "--pathspec-file-nul")
                or a.startswith("--pathspec-from-file") for a in rest) or short_flag(rest, "f") or short_flag(rest, "p")):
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


def operands(args, valued=()):
    """Return positional arguments, skipping options and their known values."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            out.extend(args[i:])
            break
        if a in valued:
            i += 1
        elif not a.startswith("-") or a == "-":
            out.append(a)
    return out


def write_targets(name, args, cwd):
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name == "sed":
        if not any(a.startswith("--in-place") or (a.startswith("-") and not a.startswith(("--", "-e", "-f"))
                   and "i" in a[1:]) for a in args):
            return []
        rest = operands(args, {"-e", "--expression", "-f", "--file"})
        if rest and rest[0] == "":
            rest.pop(0)
        explicit = any(a.startswith(("-e", "-f", "--expression", "--file")) for a in args)
        return rest if explicit else rest[1:]
    if name in ("cp", "mv", "ln", "install"):
        valued = {"-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-o", "--owner", "-g", "--group"}
        pos = operands(args, valued)
        target = None
        for i, a in enumerate(args):
            if a in ("-t", "--target-directory") and i + 1 < len(args):
                target = args[i + 1]
            elif a.startswith("--target-directory="):
                target = a.split("=", 1)[1]
            elif a.startswith("-t") and len(a) > 2:
                target = a[2:]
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
            targets.extend(os.path.join(target, os.path.basename(src.rstrip("/"))) for src in sources)
        return targets + sources if name == "mv" else targets
    if name == "truncate":
        return operands(args, {"-s", "--size", "-r", "--reference"})
    if name == "touch":
        return operands(args, {"-r", "--reference", "-d", "--date", "-t"})
    if name in ("tee", "rm", "unlink"):
        return operands(args)
    return []


def fallback(cmd, cfg):
    for rx, label, commit_rule in DENY_CMD:
        if rx.search(cmd) and not (commit_rule and cfg["allow_commit"]):
            return f"blocked {label}. Ask the user for explicit authorization."
    return None


def check_shell(cmd, cwd, cfg, depth=0):
    if depth > MAX_DEPTH:
        return fallback(cmd, cfg)
    try:
        return parse_shell(cmd, cwd, cfg, depth)
    except ParseError:
        return fallback(cmd, cfg)


def inspect_words(words, cwd, cfg, depth):
    if not words:
        return None
    if depth > MAX_DEPTH:
        return fallback(shlex.join(words), cfg)
    name, args = os.path.basename(words[0]), words[1:]
    if name == "git":
        label = git_block(args, cwd, cfg)
        if label:
            return f"blocked {label}. Ask the user for explicit authorization."
    elif name in SHELLS or name == "eval":
        scripts = [" ".join(args[1:] if args[:1] == ["--"] else args)] if name == "eval" else [
            args[n + 1] for n, arg in enumerate(args[:-1]) if arg == "-c" or (arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:])]
        for script in scripts:
            denied = check_shell(script, cwd, cfg, depth + 1)
            if denied:
                return denied
    elif name == "find":
        for i, arg in enumerate(args):
            if arg in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((j for j in range(i + 1, len(args)) if args[j] in (";", "+")), len(args))
                nested, command_cwd = strip_wrappers(args[i + 1:end], cwd)
                denied = inspect_words(nested, command_cwd, cfg, depth + 1)
                if denied:
                    return denied
    else:
        if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name) and args[:2] == ["-m", "twine"]:
            name, args = "twine", args[2:]
        # Existing deploy/publish rules, applied to the executable and subcommand only.
        values = {"gh": {"-R", "--repo", "--hostname"},
                  "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "--server", "--user", "--cluster"},
                  "helm": {"-n", "--namespace", "--kube-context", "--kubeconfig"},
                  "docker": {"-H", "--host", "--context", "--config"},
                  "npm": {"--prefix", "--registry"}, "systemctl": {"-H", "--host", "-M", "--machine"}}
        pos = operands(args, values.get(name, ()))
        sub = pos[:2] if name == "gh" else pos[:1]
        for rx, label, _ in DENY_CMD[4:6]:
            if rx.match(" ".join([name, *sub])):
                return f"blocked {label}. Ask the user for explicit authorization."
    for target in write_targets(name, args, cwd):
        denied = check_path(target, cwd, cfg, bash=True)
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


def parse_shell(cmd, cwd, cfg, depth):
    i, case_patterns, array = 0, [], False
    # Open groups as [closing word, cwd to restore, commands seen inside]: a group's output can feed a shell.
    groups = []

    def close(word, pipeline):
        """Close the innermost group ended by word; its commands join the pipeline. Return its cwd or None."""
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
                    groups.append((")", cwd, []))
            words, targets, docs, here_strings = redirects(part)
            words, command_cwd = strip_wrappers(words, cwd)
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
                        denied = check_shell(piped_text(source, source_args), command_cwd, cfg, depth + 1)
                        if denied:
                            return denied
                for script in here_strings:
                    denied = check_shell(script, command_cwd, cfg, depth + 1)
                    if denied:
                        return denied
            if separator not in ("|", "|&", "(", ")"):
                if groups:
                    groups[-1][2].extend(pipeline)
                pipeline = []
            denied = inspect_words(words, command_cwd, cfg, depth)
            if denied:
                return denied
            for target in targets:
                denied = check_path(target, command_cwd, cfg, bash=True)
                if denied:
                    return denied
            if name == "cd":
                pos = operands(args)
                if pos and not any(ch in pos[0] for ch in "$`"):
                    cwd = os.path.abspath(os.path.join(command_cwd, os.path.expanduser(pos[0])))
            if separator == ")":
                saved = close(")", pipeline)
                cwd = cwd if saved is None else saved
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
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cwd = data.get("cwd") or os.getcwd()
    f = find_cfg(cwd)
    if not f:
        return 0
    cfg = load_cfg(f)
    if cfg is None:
        return 0
    try:
        tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
        denied = None
        if tool == "Bash":
            cmd = ti.get("command", "")
            if not isinstance(cmd, str):
                raise TypeError("command must be a string")
            denied = check_shell(cmd, cwd, cfg)
        elif tool in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
            denied = check_path(ti.get("file_path") or ti.get("notebook_path") or "", cwd, cfg)
    except Exception:
        denied = "could not inspect tool operation"
    if denied:
        if cfg.get("unsafe"):
            denied += ". Guard state is unsafe. " + cfg.get("repair", "Run b3.py guard off or guard on to repair it.")
        sys.stderr.write(f"3brains guard: {denied}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
