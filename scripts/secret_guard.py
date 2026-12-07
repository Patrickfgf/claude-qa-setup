#!/usr/bin/env python3
"""secret_guard.py — PreToolUse hook (Bash): stop a `git commit` whose content looks secret.

Hook contract (code.claude.com/docs/en/hooks):
  exit 2            -> the tool call is BLOCKED; stderr is shown to Claude.
  exit 0 + JSON     -> hookSpecificOutput.permissionDecision "ask" hands the call to the user.
  any other code    -> a NON-blocking notice. (The PowerShell guard this replaces exited 1,
                       so it never blocked a single commit.)

Two tiers, so a QA repo full of test fixtures stays usable:
  BLOCK  secret files (.env, *.pem, *.key, private keys) and high-confidence tokens
         (AWS access key, private key header, GitHub/Slack/Stripe live/Anthropic tokens).
  ASK    a hard-coded password/secret/token literal: often a test fixture, sometimes real.

Threat model: an ACCIDENTAL commit of a secret by Claude or by the user through Claude's
Bash tool. It is not a defense against someone evading it on purpose; still, every
command it cannot follow (a dynamic subcommand, GIT_DIR/GIT_INDEX_FILE in the command,
a directory that is not a repo after `cd`/`-C`, unbalanced quotes, a failing git, an
internal error) falls back to "ask", never to a silent allow.

The hook runs BEFORE the command. When the command can change what gets committed
(`git add ... && git commit`, `commit -a`, `commit <paths>`, `--include`/`--only`), the
index is not final yet, so the guard scans the working tree against HEAD plus untracked
files: an over-approximation that may flag a file the commit would not take. Only ADDED
lines are scanned, so deleting a secret is never blocked. Findings name the file, line
and kind, never the value.

Not covered: git aliases (`git ci`) and commits made outside Claude's Bash tool.
A git pre-commit hook would see the final index, but on Windows it needs per-repo
installs or a global core.hooksPath that would disable the repos' own hooks.
"""

import json
import os
import re
import shlex
import subprocess
import sys

SECRET_FILE = re.compile(
    r"(^|/)(\.env(\.[^/]+)?|[^/]+\.(pem|key|pfx|p12)|id_rsa|id_ed25519|id_ecdsa)$", re.I
)
ENV_TEMPLATE = re.compile(r"(^|/)\.env\.(example|sample|template|dist)$", re.I)

HIGH = [
    ("chave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("AWS secret key", re.compile(r"(?i)aws_secret_access_key\s*[:=]\s*\S{8,}")),
    ("token GitHub", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("token Slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("chave Stripe live", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{10,}")),
    ("chave Anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
]
LOW = [
    (
        "senha/segredo literal",
        re.compile(
            r"""(?i)\b(password|passwd|pwd|senha|secret|token|api[_-]?key)\w*\s*[:=]\s*["'][^"'\s$]{4,}["']"""
        ),
    ),
    ("chave Stripe de teste", re.compile(r"\b[rs]k_test_[0-9A-Za-z]{10,}")),
]

LOOSE_COMMIT = re.compile(r"\bgit\b.*\bcommit\b", re.S)
GIT_ENV = re.compile(r"\bGIT_(DIR|INDEX_FILE|WORK_TREE|OBJECT_DIRECTORY|COMMON_DIR|NAMESPACE)\b")
SEPARATORS = {";", "&", "&&", "|", "||", "(", ")", "\n", "<", ">", ">>", "<<", ";;", "|&", "&>"}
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
MAX_UNTRACKED_BYTES = 2 * 1024 * 1024
MAX_DEPTH = 3


# ------------------------------------------------------------------ command parsing


def tokenize(command):
    """Words and separators of a shell command; quotes removed but kept together.
    ValueError if the quotes are unbalanced."""
    lex = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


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
        segment = []
        for tok in tokenize(command) + ["\n"]:
            if tok not in SEPARATORS:
                segment.append(tok)
                continue
            words, segment = [w.strip("`") for w in segment], []
            if not words:
                continue
            if words[0] in ("cd", "pushd"):
                target = words[1] if len(words) > 1 else "~"
                cwd, moved = os.path.join(cwd, os.path.expandvars(os.path.expanduser(target))), True
            elif not self.git_segment(words, cwd, moved) and depth < MAX_DEPTH:
                for w in words:  # `bash -c "git add x && git commit"`
                    if re.search(r"\s", w):
                        self.run(w, cwd, moved, depth + 1)

    def git_segment(self, words, cwd, moved):
        """Handle a segment that runs git; False if it does not."""
        git_at = next(
            (k for k, w in enumerate(words) if os.path.basename(w).lower() in ("git", "git.exe")),
            None,
        )
        if git_at is None:
            return False
        k, fwd = git_at + 1, []
        while k < len(words) and words[k].startswith("-"):
            opt, takes_value = words[k].split("=", 1)[0], words[k] in GIT_OPTS_WITH_VALUE
            if opt in ("-C", "--git-dir", "--work-tree"):
                value = (
                    words[k + 1]
                    if takes_value and k + 1 < len(words)
                    else words[k].partition("=")[2]
                )
                fwd += [opt, os.path.expandvars(os.path.expanduser(value))]
            k += 2 if takes_value else 1
        sub = words[k] if k < len(words) else ""
        if "$" in sub:
            self.found.append((cwd, tuple(fwd), "ask:subcomando do git montado em variável", moved))
        elif sub in INDEX_CHANGERS:
            self.index_touched = True
        elif sub == "commit":
            mode = "worktree" if self.index_touched else commit_mode(words[k + 1 :])
            self.found.append((cwd, tuple(fwd), mode, moved or bool(fwd)))
        return True


# ------------------------------------------------------------------ git


def git(cwd, fwd, *args, data=None):
    out = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-c", "diff.noprefix=false", "-C", cwd, *fwd, *args],
        input=data,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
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
            data = fh.read(MAX_UNTRACKED_BYTES)
    except OSError:
        return []
    if b"\0" in data[:8192]:
        return []
    return data.decode("utf-8", errors="replace").splitlines()


def changes(cwd, fwd, mode):
    """(names, [(path, line, text)]) about to be committed, or None if git cannot tell."""
    if mode == "staged":
        names = git(
            cwd, fwd, "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=d"
        )
        diff = git(cwd, fwd, "diff", "--cached", *DIFF_OPTS)
        if names is None or diff is None:
            return None
        return [n for n in names.split("\0") if n], list(added_lines(diff))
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
    lines = list(added_lines(diff))
    for name in extra:
        lines += [(name, n, text) for n, text in enumerate(file_lines(os.path.join(top, name)), 1)]
    return [n for n in names.split("\0") if n] + extra, lines


def scan(cwd, fwd, mode, moved):
    """(blocks, asks): human-readable findings; the matched values are never included."""
    if mode.startswith("ask:"):
        return [], [mode[4:]]
    if git(cwd, fwd, "rev-parse", "--git-dir") is None:
        # The session's own directory is not a repo: the commit fails by itself. A directory
        # the command moved to may simply not exist yet, so the guard cannot vouch for it.
        return [], (["não achei o repositório em %s" % cwd] if moved else [])
    found = changes(cwd, fwd, mode)
    if found is None:
        return [], ["não consegui ler o que vai ser commitado em %s" % cwd]
    names, lines = found
    blocks = [
        "arquivo de segredo: %s" % n
        for n in names
        if SECRET_FILE.search(n) and not ENV_TEMPLATE.search(n)
    ]
    asks = []
    for path, line, text in lines:
        blocks += ["%s em %s:%d" % (label, path, line) for label, rx in HIGH if rx.search(text)]
        asks += ["%s em %s:%d" % (label, path, line) for label, rx in LOW if rx.search(text)]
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
    try:
        payload = json.loads(sys.stdin.read() or "{}")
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
