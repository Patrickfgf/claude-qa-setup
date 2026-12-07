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

Only ADDED lines are scanned, so deleting a secret is never blocked. The reason names the
file, the line and the kind of match, never the value: the value must not reach the
model's context. Internal errors fail open (exit 1, a visible notice), so a bug here cannot
stop every commit.

Usage (settings.json): {"matcher": "Bash", "hooks": [{"type": "command",
  "command": "\"<python>\" \"~/.claude/scripts/secret_guard.py\""}]}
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

COMMIT = re.compile(
    r"(?:^|[;&|(]\s*|\s)git((?:\s+-[cC]\s+(?:\"[^\"]*\"|'[^']*'|\S+))*)\s+commit\b(.*)", re.S
)


def parse_commit(command):
    """(repo_dir_or_None, commit_all) for a command that runs `git commit`, else None."""
    m = COMMIT.search(command)
    if not m:
        return None
    repo = None
    try:
        opts = shlex.split(m.group(1), posix=True)
    except ValueError:
        opts = m.group(1).split()
    for flag, value in zip(opts, opts[1:]):
        if flag == "-C":
            repo = value
    rest = m.group(2).split("&&")[0].split(";")[0]
    commit_all = bool(re.search(r"(^|\s)(--all\b|-[a-zA-Z]*a[a-zA-Z]*\b)", rest))
    return repo, commit_all


def git(repo, *args):
    out = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", repo, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return out.stdout if out.returncode == 0 else None


def added_lines(diff):
    """(path, line_number, text) for every added line of a unified diff."""
    path, line = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path:
            yield path, line, raw[1:]
            line += 1
        elif not raw.startswith("-"):
            line += 1


def scan(repo, commit_all):
    """(blocks, asks): lists of human-readable findings, values never included."""
    base = (
        ["diff", "HEAD"]
        if commit_all and git(repo, "rev-parse", "--verify", "-q", "HEAD")
        else ["diff", "--cached"]
    )
    names = git(repo, *base, "--name-only", "--diff-filter=AM")
    diff = git(repo, *base, "--unified=0", "--no-color", "--no-ext-diff")
    if names is None or diff is None:
        return [], []
    blocks = [
        "arquivo de segredo: %s" % n
        for n in names.splitlines()
        if SECRET_FILE.search(n) and not ENV_TEMPLATE.search(n)
    ]
    asks = []
    for path, line, text in added_lines(diff):
        for label, rx in HIGH:
            if rx.search(text):
                blocks.append("%s em %s:%d" % (label, path, line))
        for label, rx in LOW:
            if rx.search(text):
                asks.append("%s em %s:%d" % (label, path, line))
    return blocks, asks


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    command = (
        ((payload.get("tool_input") or {}).get("command") or "")
        if isinstance(payload, dict)
        else ""
    )
    parsed = parse_commit(command)
    if not parsed:
        return 0
    cwd = payload.get("cwd") or os.getcwd()
    repo = os.path.join(cwd, parsed[0]) if parsed[0] else cwd
    blocks, asks = scan(repo, parsed[1])
    if blocks:
        sys.stderr.write(
            "BLOQUEADO pelo secret_guard: o commit parece conter segredo. Tire do commit "
            "(e do histórico), use variável de ambiente ou .env fora do git. Achados:\n- "
            + "\n- ".join(blocks)
            + "\n"
        )
        return 2
    if asks:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "ask",
                        "permissionDecisionReason": "secret_guard: possível segredo literal (confirme se é só dado de teste): "
                        + "; ".join(asks),
                    }
                },
                ensure_ascii=False,
            )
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
    except Exception as exc:  # fail open, visibly: a bug here must not block every commit
        sys.stderr.write(
            "secret_guard: erro interno, commit NÃO verificado (%s)\n" % exc.__class__.__name__
        )
        sys.exit(1)
