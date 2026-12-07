"""SessionEnd hook: append a minimal auto-log to the obsidian-brain vault, then sync it.

Deterministic layer of the end-session automation (no LLM, no token cost).
Rich extraction (Feito/TODOs/Decisoes) still comes from the /end-session skill.
Must NEVER block session shutdown: swallow errors, always exit 0.

After writing, it hands the vault to brain_sync.py in the background (commit, pull
--rebase, push). Up to 2026-09-25 the auto-log was written and never committed: it sat
untracked until the next /end-session, and when the other PC pushed the same day's log
first, the next pull refused to run (and an --autostash pull left a stash that would not
re-apply). Committing right away turns that collision into an ordinary union merge.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime

BRAIN_DIR = os.environ.get("BRAIN_DIR") or os.path.join(os.path.expanduser("~"), "obsidian-brain")
# Claude Code kills the hook at 30s (settings.json). Three git probes of up to 10s each
# plus the sync launch could pass that and lose the log, so they share one budget.
BUDGET_S = float(os.environ.get("BRAIN_HOOK_BUDGET_S", "20"))
_DEADLINE = time.monotonic() + BUDGET_S
# No console window per child on Windows (0 elsewhere): the hook runs with no visible console.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(cwd, *args):
    """stdout of a git probe, or "" when it fails or the hook's time budget is spent."""
    remaining = _DEADLINE - time.monotonic()
    if remaining < 1:
        return ""
    try:
        r = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=min(10, remaining),
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
        )
        return r.stdout.strip()
    except Exception:
        return ""


def repo_root(cwd):
    """The nearest directory at or above cwd that holds .git, or None."""
    d = os.path.abspath(cwd)
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        if os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def project_name(cwd):
    """THE rule for which vault folder a session belongs to, shared by the hook, /resume and
    /end-session (they call `session_end_log.py --project-name`): the nearest .brain-project
    up to the repo root, else the repo root's name, else the cwd's. The skills used to look
    only at the root and the hook fell back to the cwd's name: a session in site/ logged
    under two names."""
    root = repo_root(cwd)
    return brain_project_name(cwd) or os.path.basename(os.path.normpath(root or cwd))


def brain_project_name(cwd):
    """Nome declarado em .brain-project no cwd ou no ancestral mais proximo ate a raiz do repo
    (1a linha nao vazia, '#' comenta), ou None."""
    d = os.path.abspath(cwd)
    marker = None
    while True:
        if os.path.isfile(os.path.join(d, ".brain-project")):
            marker = os.path.join(d, ".brain-project"); break
        if os.path.exists(os.path.join(d, ".git")) or os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    if not marker:
        return None
    try:
        with open(marker, encoding="utf-8-sig") as fh:  # -sig: drop a Windows BOM
            for line in fh:
                name = line.split("#", 1)[0].strip()
                if name and name not in (".", "..") and "/" not in name and "\\" not in name:
                    return name
    except (OSError, UnicodeDecodeError):
        pass
    return None


def main():
    try:
        # Bytes, decoded as UTF-8: Claude Code sends UTF-8, but Windows Python decodes a
        # piped stdin with the ANSI codepage (cp1252), which turns "Projeto_Café" into
        # "Projeto_JarÃ©" — a cwd that does not exist, so the session would not be logged.
        data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except Exception:
        return
    # /clear wipes context but the user keeps working — not an end of session
    if data.get("reason") == "clear":
        return
    cwd = data.get("cwd") or ""
    # only log work sessions (cwd inside a git repo — the root or any subfolder)
    if not cwd or not repo_root(cwd):
        return
    # Only into the real, cloned vault. Creating ~/obsidian-brain here on a machine that has
    # not cloned it yet made a plain folder that then blocked `git clone`, and the logs in
    # it never synced.
    if not os.path.isdir(os.path.join(BRAIN_DIR, ".git")):
        return
    # .brain-project vence o nome da pasta: o mesmo repo vive em pastas com nomes
    # diferentes nos dois PCs, e o nome da pasta bifurcou logs e memoria por 6 semanas.
    projeto = project_name(cwd)
    log_dir = os.path.join(BRAIN_DIR, "logs", projeto)
    os.makedirs(log_dir, exist_ok=True)
    now = datetime.now()
    log_file = os.path.join(log_dir, now.strftime("%Y-%m-%d") + ".md")
    branch = git(cwd, "branch", "--show-current")
    commits = git(cwd, "log", "--oneline", "--since=midnight")
    dirty = len(
        [l for l in git(cwd, "status", "--porcelain").splitlines() if l.strip()]
    )
    lines = []
    if not os.path.exists(log_file):
        lines += ["# Session: " + now.strftime("%Y-%m-%d"), ""]
    lines += ["## Sessao encerrada (auto-log " + now.strftime("%H:%M") + ")", ""]
    lines.append("- **Branch:** " + (branch or "?"))
    lines.append("- **Arquivos nao commitados:** " + str(dirty))
    if commits:
        lines.append("- **Commits de hoje:**")
        lines += ["  - " + c for c in commits.splitlines()]
    else:
        lines.append("- **Commits de hoje:** nenhum")
    lines.append("")
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    start_background_sync(projeto)


def start_background_sync(projeto):
    """brain_sync.py sync-bg detaches and returns at once: shutdown never waits on the network."""
    sync = os.path.join(os.path.dirname(os.path.abspath(__file__)), "brain_sync.py")
    if os.environ.get("BRAIN_SYNC_DISABLE") or not os.path.isfile(sync):
        return
    subprocess.run([sys.executable, sync, "sync-bg", "--project", projeto],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                   creationflags=NO_WINDOW)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--project-name"]:
        # For the skills: `session_end_log.py --project-name "$(pwd -W 2>/dev/null || pwd)"`
        _reconf = getattr(sys.stdout, "reconfigure", None)  # UTF-8 out: "Projeto_Café" via a pipe
        if _reconf is not None:
            try:
                _reconf(encoding="utf-8")
            except (OSError, ValueError):
                pass
        print(project_name(sys.argv[2] if len(sys.argv) > 2 else os.getcwd()))
        sys.exit(0)
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
