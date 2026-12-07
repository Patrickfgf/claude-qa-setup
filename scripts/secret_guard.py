#!/usr/bin/env python3
"""secret_guard.py — PreToolUse hook (Bash): stop a `git commit` whose content looks secret.

Hook contract (code.claude.com/docs/en/hooks):
  exit 2            -> the tool call is BLOCKED; stderr is shown to Claude.
  exit 0 + JSON     -> hookSpecificOutput.permissionDecision "ask" hands the call to the user.
  any other code    -> a NON-blocking notice. (The PowerShell guard this replaces exited 1,
                       so it never blocked a single commit.)

Two tiers, so a QA repo full of test fixtures stays usable:
  BLOCK  secret files (.env, *.pem, *.key, private keys) and high-confidence tokens
         (AWS keys, private key header, GitHub/Slack/Stripe live/Anthropic tokens).
  ASK    a hard-coded password/secret/token literal or credentials in a URL: often a
         test fixture, sometimes real.

Threat model: an ACCIDENTAL commit of a secret by Claude or by the user through Claude's
Bash tool. It is not a defense against someone evading it on purpose; still, every
command it cannot follow (a dynamic subcommand, GIT_DIR/GIT_INDEX_FILE in the command,
a directory that is not a repo after `cd`/`-C`, unbalanced quotes, a git that fails or
is too slow, a tree too big to scan, an internal error) falls back to "ask", never to a
silent allow.

The hook runs BEFORE the command. When the command can change what gets committed
(`git add ... && git commit`, `commit -a`, `commit <paths>`, `--include`/`--only`), the
index is not final yet, so the guard scans the working tree against HEAD plus untracked
files: an over-approximation that may flag a file the commit would not take. Only ADDED
lines are scanned, so deleting a secret is never blocked. Findings name the file, line
and kind, never the value.

Not covered: git aliases (`git ci`), commits made outside Claude's Bash tool, file
contents under vendor folders (node_modules, .venv...; their names are still checked).
A git pre-commit hook would see the final index, but on Windows it needs per-repo
installs or a global core.hooksPath that would disable the repos' own hooks.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import time

SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.[^/]+)?|[^/]+\.(pem|key|pfx|p12)|id_rsa|id_ed25519|id_ecdsa)$", re.I
)
ENV_TEMPLATE = re.compile(r"(^|/)\.env\.(example|sample|template|dist)$", re.I)

HIGH = [
    ("chave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "AWS secret key",
        re.compile(
            r"""(?i)aws_secret_access_key["']?\s*[:=]\s*["']?[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])"""
        ),
    ),
    ("token GitHub", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("token Slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("chave Stripe live", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{10,}")),
    ("chave Anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
]
# A secret-looking name: a keyword at a word start or camelCase hump, plus any suffix
# (PASSWORD_PROD, secretKey) unless a part of it says the value is not the secret itself
# (secret_name, token_url, tokenizer). The suffix is BOUNDED (at most 5 parts of 32
# characters): each start then costs O(1), so a line like "password_password_..." stays
# linear instead of running past the hook timeout, which would let the command through.
BENIGN_PART = (
    r"(?i:names?|ids?|types?|files?|paths?|dirs?|env|refs?|arn|len|length|count|urls?|uris?"
    r"|endpoints?|izers?|ize[ds]?|ization|manager|headers?|fields?|labels?|policy|hints?"
    r"|prompts?|regex|pattern|template|placeholder|ttl|expiry|expires|hash|version)"
)
NAME_PART = r"(?!%s(?![A-Za-z0-9]))[A-Za-z0-9]{1,32}" % BENIGN_PART
SECRET_NAME = (
    r"(?:(?<![A-Za-z0-9])|(?<=[a-z0-9])(?=[A-Z]))"
    r"(?i:password|passwd|pwd|senha|secret|api[_-]?key|(?:access|auth|bearer|refresh|csrf|id)?[_-]?token)"
    r"(?:[_-]?%s)?(?:[_-]%s){0,4}" % (NAME_PART, NAME_PART)
)
LOW = [
    ("senha/segredo literal", re.compile(SECRET_NAME + r"""["']?\s*[:=]\s*["'][^"'\s$]{4,}["']""")),
    ("credencial em URL", re.compile(r"""(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@'"]+:[^/\s@'"]{3,}@""")),
    ("chave Stripe de teste", re.compile(r"\b[rs]k_test_[0-9A-Za-z]{10,}")),
]
# Backstop for names too long for SECRET_NAME's bounded suffix. The lookbehind lets each
# identifier be tried from its first character only, so this pass is linear too; any
# keyword in a long name is enough (no benign list here: such names are rare).
LONG_NAME_LITERAL = re.compile(
    r"""(?<![A-Za-z0-9_-])([A-Za-z0-9_-]{40,})["']?\s*[:=]\s*["'][^"'\s$]{4,}["']"""
)
SECRET_WORD = re.compile(r"(?i)password|passwd|pwd|senha|secret|api[_-]?key|token")


def long_secret_name(text):
    return any(SECRET_WORD.search(m.group(1)) for m in LONG_NAME_LITERAL.finditer(text))


LOOSE_COMMIT = re.compile(r"\bgit\b.*\bcommit\b", re.S)
GIT_ENV = re.compile(r"\bGIT_(DIR|INDEX_FILE|WORK_TREE|OBJECT_DIRECTORY|COMMON_DIR|NAMESPACE)\b")
# group 1: `<<'EOF'`, 4: the rest of that line, 5: the body. `<<<` is a here-string, not this.
HEREDOC = re.compile(
    r"""(?<!<)(<<-?[ \t]*(['"]?)([A-Za-z_][A-Za-z0-9_]*)\2)([^\n]*)\n(.*?\n)?[ \t]*\3[ \t]*(?=\n|$)""",
    re.S,
)
PUNCTUATION = "();<>|&\n"
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "cmd", "powershell", "pwsh", "eval"}
WRAPPERS = {"env", "sudo", "command", "exec", "nohup", "time", "xargs"}
RESERVED = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "!", "{", "}"}
GIT_OPTS_WITH_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
}
INDEX_CHANGERS = {
    "add",
    "stage",
    "rm",
    "mv",
    "apply",
    "restore",
    "reset",
    "checkout",
    "stash",
    "update-index",
}
COMMIT_LONG_WITH_VALUE = (
    "--message",
    "--file",
    "--author",
    "--date",
    "--template",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--cleanup",
    "--trailer",
)
COMMIT_LONG_WORKTREE = (
    "--all",
    "--include",
    "--only",
    "--pathspec-from-file",
    "--interactive",
    "--patch",
)
DIFF_OPTS = [
    "--unified=0",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--no-relative",
    "--src-prefix=a/",
    "--dst-prefix=b/",
]
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
VENDOR_DIRS = {
    "node_modules",
    ".venv",
    "venv",
    "site-packages",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_UNTRACKED_FILES = int(os.environ.get("SECRET_GUARD_MAX_FILES") or 2000)
GIT_TIMEOUT_S = (
    10  # the hook itself gets 30 s; past that, Claude Code lets the command run unchecked
)
SCAN_BUDGET_S = int(os.environ.get("SECRET_GUARD_BUDGET_S") or 20)
DEADLINE = time.monotonic() + SCAN_BUDGET_S
MAX_DEPTH = 3


# ------------------------------------------------------------------ command parsing


def split_heredocs(command):
    """(command without heredoc bodies, [bodies in order]). A body is data for most
    commands (a commit message, a file), and an apostrophe in it is not a quote; it is
    a script only when a shell reads it, which Walk.run decides."""
    bodies = []

    def cut(m):
        bodies.append(m.group(5) or "")
        return m.group(1) + m.group(4)

    return HEREDOC.sub(cut, command), bodies


def tokenize(command):
    """Words and operators of a shell command, quotes removed but kept together.
    ValueError if the quotes are unbalanced."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=PUNCTUATION)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def is_operator(tok):
    return tok != "" and all(c in PUNCTUATION for c in tok)


def is_redirect(tok):
    return tok[0] in "<>" or tok in ("&>", "&>>")


def command_word(words):
    """Index of the word that names the command: skips VAR=value, wrappers like env, sudo
    and shell keywords (`then git commit`)."""
    for k, w in enumerate(words):
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w) or program(w) in WRAPPERS or w in RESERVED:
            continue
        return k
    return None


def program(word):
    name = os.path.basename(word.replace("\\", "/")).lower()
    return name[:-4] if name.endswith(".exe") else name


def local_path(cwd, target):
    """Resolve a cd/-C target the way the shell would; None when it cannot be known here
    (a variable, `cd -`, or a relative path after such a directory)."""
    if target == "-" or "$" in target or "`" in target:
        return None
    target = os.path.expandvars(os.path.expanduser(target))
    if os.name == "nt":  # Git Bash: /c/Users/x -> c:/Users/x
        target = re.sub(r"^/([a-zA-Z])(?=/|$)", r"\1:", target)
    if cwd is None:
        return target if os.path.isabs(target) else None
    return os.path.join(cwd, target)


def long_option(tok, options):
    """git accepts any unambiguous prefix of a long option (`--al` is `--all`)."""
    name = tok.split("=", 1)[0]
    return name in options or (len(name) > 3 and any(o.startswith(name) for o in options))


def commit_mode(args):
    """'worktree' if this commit can take content that is not staged yet, else 'staged'."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return "worktree" if args[i + 1 :] else "staged"
        if tok.startswith("--"):
            if long_option(tok, COMMIT_LONG_WORKTREE):
                return "worktree"
            if long_option(tok, COMMIT_LONG_WITH_VALUE) and "=" not in tok:
                i += 1
        elif tok.startswith("-") and len(tok) > 1:
            for j, ch in enumerate(tok[1:]):
                if ch in "aiop":
                    return "worktree"
                if ch in "mFcCt":  # the value is the rest of the cluster, or the next word
                    i += 1 if j == len(tok) - 2 else 0
                    break
                if ch in "uS":  # optional value, always attached
                    break
        else:
            return "worktree"  # a pathspec: `git commit file.py`
        i += 1
    return "staged"


class Walk:
    """Every `git commit` a command runs, as (cwd, forwarded git options, mode, moved), where
    mode is 'staged', 'worktree' or 'ask:<reason>' and moved says the directory came from
    the command (`cd`, `-C`, `--git-dir`) rather than from the session."""

    def __init__(self):
        self.found, self.index_touched = [], False

    def run(self, command, cwd, moved=False, depth=0):
        """cwd None means the command moved to a directory the guard cannot resolve."""
        command, bodies = split_heredocs(command)
        segment, stdin, piped, pending, heredocs = [], [], [], None, 0
        for tok in tokenize(command) + ["\n"]:
            if not is_operator(tok):
                if pending == "herestring":  # `bash <<< "git commit -a"`: input, not an argument
                    stdin.append(tok)
                elif pending is None:
                    segment.append(tok.strip("`"))
                pending = None  # else: the target of a redirection, not an argument
                continue
            if is_redirect(tok):
                if segment and segment[-1].isdigit():
                    segment.pop()  # the fd of `2>&1`, `2>/dev/null`
                if tok == "<<":
                    stdin += bodies[heredocs : heredocs + 1]
                    heredocs += 1
                pending = "herestring" if tok == "<<<" else "target"
                continue
            pending = None
            if segment:
                cwd, moved = self.segment(segment, cwd, moved, depth, piped + stdin)
            piped = piped + stdin if tok in ("|", "|&") else []  # `cat <<EOF | bash`
            segment, stdin = [], []

    def segment(self, words, cwd, moved, depth, stdin=()):
        """Handle one simple command whose standard input may carry scripts (heredocs,
        here-strings); returns the (cwd, moved) for the next one."""
        head = command_word(words)
        if head is None:
            return cwd, moved
        name = program(words[head])
        if name in ("cd", "pushd", "popd"):
            target = words[head + 1] if len(words) > head + 1 and name != "popd" else "~"
            return (None if name == "popd" else local_path(cwd, target)), True
        if (
            name in SHELLS and depth < MAX_DEPTH
        ):  # `bash -c "git add x && git commit"`, `bash <<EOF`
            for script in [w for w in words[head + 1 :] if re.search(r"\s", w)] + list(stdin):
                self.run(script, cwd, moved, depth + 1)
        # git right at the command word, or after a wrapper's options (`env -i git commit`)
        at = next((k for k in range(head, len(words)) if program(words[k]) == "git"), None)
        if at is not None:
            self.git(words[at + 1 :], cwd, moved)
        return cwd, moved

    def git(self, args, cwd, moved):
        if cwd is None:
            self.found.append(
                (None, (), "ask:o comando muda para uma pasta que o guard não resolve", True)
            )
            return
        k, fwd = 0, []
        while k < len(args) and args[k].startswith("-"):
            opt, takes_value = args[k].split("=", 1)[0], args[k] in GIT_OPTS_WITH_VALUE
            if opt in ("-C", "--git-dir", "--work-tree"):
                value = (
                    args[k + 1] if takes_value and k + 1 < len(args) else args[k].partition("=")[2]
                )
                resolved = local_path(cwd, value)
                if resolved is None:
                    self.found.append((cwd, (), "ask:caminho do git montado em variável", True))
                    return
                fwd += [opt, resolved]
            k += 2 if takes_value else 1
        sub = args[k] if k < len(args) else ""
        if "$" in sub:
            self.found.append((cwd, tuple(fwd), "ask:subcomando do git montado em variável", moved))
        elif sub in INDEX_CHANGERS:
            self.index_touched = True
        elif sub == "commit":
            mode = "worktree" if self.index_touched else commit_mode(args[k + 1 :])
            self.found.append((cwd, tuple(fwd), mode, moved or bool(fwd)))


# ------------------------------------------------------------------ git


def git(cwd, fwd, *args, data=None):
    try:
        out = subprocess.run(
            [
                "git",
                "-c",
                "core.quotepath=false",
                "-c",
                "diff.noprefix=false",
                "-C",
                cwd,
                *fwd,
                *args,
            ],
            input=data,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def unquote_path(raw):
    if raw.startswith('"') and raw.endswith('"'):
        raw = raw[1:-1].replace('\\"', '"').replace("\\t", "\t").replace("\\\\", "\\")
    if raw == "/dev/null":
        return None
    return raw[2:] if raw.startswith("b/") else raw


def added_lines(diff):
    """(path, line_number, text) for every added line. Headers are read only between a
    `diff --git` line and its first hunk; inside a hunk, lines are consumed by the hunk's
    own counts, so an added line that looks like a header cannot change the path."""
    path, line, old_left, new_left, in_header = None, 0, 0, 0, False
    for raw in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            if raw.startswith("+"):
                if path:
                    yield path, line, raw[1:]
                line, new_left = line + 1, new_left - 1
            elif raw.startswith("-"):
                old_left -= 1
            elif not raw.startswith("\\"):
                line, old_left, new_left = line + 1, old_left - 1, new_left - 1
            continue
        if raw.startswith("diff --git "):
            path, in_header = None, True
        elif in_header and raw.startswith("+++ "):
            path = unquote_path(raw[4:])
        elif raw.startswith("@@"):
            m = HUNK.match(raw)
            if m:
                old_left = int(m.group(1)) if m.group(1) is not None else 1
                line = int(m.group(2))
                new_left = int(m.group(3)) if m.group(3) is not None else 1
                in_header = False


def untracked(cwd, fwd):
    """Untracked, non-ignored files, relative to the repo root (porcelain paths always are)."""
    status = git(cwd, fwd, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status is None:
        return None
    names, skip = [], False
    for entry in status.split("\0"):
        if skip:
            skip = False
        elif entry.startswith("?? "):
            names.append(entry[3:])
        elif entry[:1] in ("R", "C"):
            skip = True  # a rename's next entry is its old path
    return names


def file_lines(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES)
    except OSError:
        return [], 0
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # UTF-16, e.g. a PowerShell 5 `>` redirect
        return data.decode("utf-16", errors="replace").splitlines(), len(data)
    if b"\0" in data[:8192]:
        return [], len(data)
    return data.decode("utf-8", errors="replace").splitlines(), len(data)


def untracked_lines(top, names):
    """(lines, problem) for the untracked files' contents, within the scan budget."""
    readable = [n for n in names if not VENDOR_DIRS.intersection(n.split("/")[:-1])]
    if len(readable) > MAX_UNTRACKED_FILES:
        return [], "%d arquivos não rastreados, mais do que dá para varrer a tempo" % len(readable)
    lines, total = [], 0
    for name in readable:
        content, size = file_lines(os.path.join(top, name))
        total += size
        if total > MAX_TOTAL_BYTES:
            return lines, "arquivos não rastreados grandes demais para varrer a tempo"
        lines += [(name, n, text) for n, text in enumerate(content, 1)]
    return lines, None


def changes(cwd, fwd, mode):
    """(names, [(path, line, text)], problem) about to be committed, or None if git cannot tell."""
    if mode == "staged":
        names = git(
            cwd, fwd, "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=d"
        )
        diff = git(cwd, fwd, "diff", "--cached", *DIFF_OPTS)
        if names is None or diff is None:
            return None
        return [n for n in names.split("\0") if n], list(added_lines(diff)), None
    base = (
        "HEAD"
        if git(cwd, fwd, "rev-parse", "--verify", "-q", "HEAD")
        else (git(cwd, fwd, "hash-object", "-t", "tree", "--stdin", data="") or "").strip()
    )
    names = git(cwd, fwd, "diff", base, "--name-only", "-z", "--no-renames", "--diff-filter=d")
    diff = git(cwd, fwd, "diff", base, *DIFF_OPTS)
    extra = untracked(cwd, fwd)
    top = (git(cwd, fwd, "rev-parse", "--show-toplevel") or "").strip()
    if not base or names is None or diff is None or extra is None or not top:
        return None
    lines, problem = untracked_lines(top, extra)
    return [n for n in names.split("\0") if n] + extra, list(added_lines(diff)) + lines, problem


def scan(cwd, fwd, mode, moved):
    """(blocks, asks): human-readable findings; the matched values are never included."""
    if mode.startswith("ask:"):
        return [], [mode[4:]]
    if git(cwd, fwd, "rev-parse", "--git-dir") is None:
        # The session's own directory is not a repo: the commit fails by itself. A directory
        # the command moved to may simply not exist yet, so the guard cannot vouch for it.
        unsure = moved or not os.path.isdir(cwd)
        return [], (["não achei o repositório em %s" % cwd] if unsure else [])
    found = changes(cwd, fwd, mode)
    if found is None:
        return [], ["não consegui ler (a tempo) o que vai ser commitado em %s" % cwd]
    names, lines, problem = found
    blocks = [
        "arquivo de segredo: %s" % n
        for n in names
        if SECRET_FILE.search(n) and not ENV_TEMPLATE.search(n)
    ]
    asks = [problem] if problem else []
    for path, line, text in lines:
        if time.monotonic() > DEADLINE:  # past it, Claude Code would run the command unchecked
            asks.append("a varredura passou de %d s e parou em %s:%d" % (SCAN_BUDGET_S, path, line))
            break
        blocks += ["%s em %s:%d" % (label, path, line) for label, rx in HIGH if rx.search(text)]
        asks += ["%s em %s:%d" % (label, path, line) for label, rx in LOW if rx.search(text)]
        if long_secret_name(text):
            asks.append("senha/segredo literal em %s:%d" % (path, line))  # same text: deduplicated
    return blocks, asks


# ------------------------------------------------------------------ hook


def ask(reasons):
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": "secret_guard: " + "; ".join(reasons),
                }
            },
            ensure_ascii=False,
        )
    )
    return 0


def main():
    try:  # Claude Code sends UTF-8 whatever the console code page is
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not isinstance(command, str) or "commit" not in re.sub(r"[\"'\\]", "", command):
        return 0
    cwd = payload.get("cwd") or os.getcwd()
    walk = Walk()
    try:
        walk.run(command, cwd)
    except ValueError:
        return (
            ask(["não consegui interpretar o comando; confira o que vai ser commitado"])
            if LOOSE_COMMIT.search(command)
            else 0
        )
    if walk.found and GIT_ENV.search(command):
        return ask(
            [
                "o comando muda GIT_DIR/GIT_INDEX_FILE e o guard não consegue seguir; confira o commit"
            ]
        )
    blocks, asks, worktree = [], [], False
    for repo, fwd, mode, moved in dict.fromkeys(walk.found):
        b, a = scan(repo, fwd, mode, moved)
        blocks, asks, worktree = (
            blocks + b,
            asks + a,
            worktree or (mode == "worktree" and bool(b or a)),
        )
    note = (
        (
            " (o comando muda o índice antes do commit, então conferi também arquivos ainda não"
            " adicionados)"
        )
        if worktree
        else ""
    )
    if blocks:
        sys.stderr.write(
            "BLOQUEADO pelo secret_guard: o commit parece conter segredo%s. Tire do commit "
            "(e do histórico), use variável de ambiente ou .env ignorado pelo git. Achados:\n- "
            % note
            + "\n- ".join(dict.fromkeys(blocks))
            + "\n"
        )
        return 2
    if asks:
        return ask(
            [
                "possível segredo ou commit não verificado%s: %s"
                % (note, "; ".join(dict.fromkeys(asks)))
            ]
        )
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        _reconf = getattr(_stream, "reconfigure", None)
        if _reconf is not None:
            try:
                _reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    try:
        sys.exit(main())
    except Exception as exc:  # never a silent allow: hand the decision to the user
        sys.exit(ask(["erro interno (%s), commit NÃO verificado" % exc.__class__.__name__]))
