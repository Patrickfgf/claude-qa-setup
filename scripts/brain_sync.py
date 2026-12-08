#!/usr/bin/env python3
"""brain_sync.py — the ONE way the obsidian-brain vault syncs with its remote.

Used by /resume (start of a session), /end-session (end) and the SessionEnd hook
(background, after every session). Before this script each caller had its own inline
git: /resume stashed a dirty tree (``pull --autostash``), /end-session committed first,
the hook wrote the auto-log and never committed. Eleven sync incidents between
2026-08-05 and 2026-09-25 came from that mix: a stash that would not re-apply, an
uncommitted auto-log colliding with the same file arriving from the other PC, and a
shared manifest both PCs rewrote (that last one is fixed in memory_bridge.py v5).

The procedure, always the same:
  1. take a lock (two Claude sessions on one machine sync the same vault);
  2. refuse — BEFORE committing anything — a repo that is mid-rebase/merge, has a
     stray index.lock, or has a detached HEAD, and say how to fix it. Committing first
     and refusing after would strand that commit (a detached-HEAD commit vanishes on
     the ``git checkout main`` the refusal recommends);
  3. ``fetch`` (network, with a timeout; offline, the local steps still run), so the next
     step knows every version the other PC published;
  4. make each Claude memory folder a link into the vault (link_memory.py), then export
     what is still not linked (memory_bridge.py);
  5. commit EVERYTHING local — tracked, untracked, Obsidian edits. A clean tree is what
     lets git merge instead of stash: daily logs then merge with the ``union`` driver
     declared in the vault's .gitattributes, and an untracked file can no longer block
     the pull;
  6. ``rebase`` (local, never killed midway — a rebase killed by a timeout leaves
     rebase-merge/ and index.lock behind), after committing any note a Claude session
     wrote meanwhile. On a conflict, ``rebase --abort`` and name the files: a real conflict
     (the same _open-todos.md line edited on both PCs) must reach a human, and aborting
     leaves every local commit intact;
  7. push (one retry if the other PC pushed in between; a push the remote refuses on
     purpose — a hook, a file too large — is reported as blocked, not as "offline").

Design rules (like memory_bridge.py): NEVER break the caller — every outcome exits 0 and
prints one ``sync:`` line saying what happened. Nothing is ever deleted or overwritten
without a commit. Network calls have a timeout and never prompt for credentials.

Usage:
  brain_sync.py sync [--project NAME --date YYYY-MM-DD] [--background]
  brain_sync.py sync-bg [--project NAME]     # detach and return at once (SessionEnd hook)
  brain_sync.py setup-sync                   # /resume: fast-forward the setup checkout (never pushes)

Env overrides (for testing): BRAIN_DIR, BRIDGE_HOST, BRAIN_SYNC_TIMEOUT,
BRAIN_SYNC_LOCK_WAIT, BRAIN_SYNC_LOG, BRAIN_SETUP_DIR.
"""

import json
import os
import socket
import subprocess
import sys
import time
from collections import namedtuple
from datetime import datetime

HOME = os.path.expanduser("~")
BRAIN_DIR = os.environ.get("BRAIN_DIR", os.path.join(HOME, "obsidian-brain"))
# Same normalization as memory_bridge.py: macOS answers with and without ".local".
_RAW_HOST = os.environ.get("BRIDGE_HOST") or socket.gethostname() or "UNKNOWN-HOST"
HOST = (_RAW_HOST if _RAW_HOST.replace(".", "").isdigit() else _RAW_HOST.split(".")[0]).upper()
NETWORK_TIMEOUT_S = int(os.environ.get("BRAIN_SYNC_TIMEOUT", "60"))
LOCK_WAIT_S = int(os.environ.get("BRAIN_SYNC_LOCK_WAIT", "30"))
LOCK_STALE_S = 300  # a sync takes seconds; a lock this old whose owner cannot be checked is dead
LOCK_MAX_S = 6 * 3600  # even with a live pid: after a reboot the pid may belong to someone else
BG_LOG = os.environ.get("BRAIN_SYNC_LOG", os.path.join(HOME, ".claude", "logs", "brain_sync.log"))


def _own_checkout():
    """The setup checkout this script runs from: ~/.claude/scripts is a link to <repo>/scripts
    and realpath follows it, so the repo can be cloned under any name."""
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return root if os.path.isdir(os.path.join(root, ".git")) else None


SETUP_DIR = (
    os.environ.get("BRAIN_SETUP_DIR") or _own_checkout() or os.path.join(HOME, "claude-code-setup")
)

# Never block on a credential prompt: in the background nobody is there to answer it.
GIT_ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", GCM_INTERACTIVE="never")

# The background sync runs as a DETACHED_PROCESS, which has no console: every console
# child it starts (git, git-remote-https, git-credential-manager, taskkill) would open a
# visible window of its own — a burst of flashing "github" consoles on every VS Code close.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Push output that means "the other PC got there first" (pull again) as opposed to a
# remote that refuses the push on purpose ("[remote rejected]", "hook declined", GH001).
RACE_MARKERS = ("fetch first", "non-fast-forward", "[rejected]")

for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if _reconf is not None:
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def say(msg):
    print("sync: " + msg, flush=True)


def _kill_tree(proc):
    """Kill proc AND what it started. git fetch/push run git-remote-https or ssh as a child;
    killing only git.exe left that child holding the output pipe, and the wait for EOF on
    it hung the sync well past its timeout (Windows: subprocess.run waits on the pipes)."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
                creationflags=NO_WINDOW,
            )
        else:
            os.killpg(proc.pid, 9)  # its own group: see start_new_session in _run
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _run(cmd, timeout=None, data=False):
    """(returncode, output) of cmd. stdout+stderr, or stdout only with data=True.
    A timeout kills the whole process tree and returns 124."""
    kwargs = {
        "env": GIT_ENV,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True  # a process group, so _kill_tree reaches the helpers
    else:
        kwargs["creationflags"] = NO_WINDOW  # see NO_WINDOW: no console window per git call
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except OSError as e:
        return 127, str(e)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass  # something outside the tree still holds the pipe: do not wait for it
        return 124, "timeout after %ss" % timeout
    return proc.returncode, (out if data else out + err).strip()


def git(*args, timeout=None, data=False):
    """(returncode, combined output). A timeout counts as failure (returncode 124).

    data=True returns stdout only: for output parsed as file names, paths or a branch.
    On Windows, core.autocrlf makes git warn "CRLF will be replaced by LF" on stderr, and
    mixed in, that warning was read as one more conflicted file (every sync refused).
    core.quotepath=false: paths print as UTF-8 ("Projeto_Café"), not C-quoted octal
    ("Projeto_Jar\\303\\251"), which the conflict message's own git commands cannot use."""
    return _run(
        ["git", "-c", "core.quotepath=false", "-C", BRAIN_DIR, *args], timeout=timeout, data=data
    )


def last_line(out, default):
    """The line of git's output that names the problem: the first fatal:/error: line (git
    ends with advice such as "and the repository exists."), else the last line."""
    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    for line in lines:
        if line.startswith(("fatal:", "error:")):
            return line
    return lines[-1] if lines else default


def git_path(name):
    rc, out = git("rev-parse", "--git-path", name, data=True)
    path = out.splitlines()[-1] if rc == 0 and out else os.path.join(".git", name)
    return path if os.path.isabs(path) else os.path.join(BRAIN_DIR, path)


class Refused(Exception):
    """The vault is in a state this script must not touch; the message says how to fix it."""


class CommitFailed(Exception):
    pass


# ---------------------------------------------------------------- lock + outcome record


def _lock_owner_alive(path):
    """True/False when the pid written in the lock can be checked, None when it cannot
    (Windows: os.kill(pid, 0) would send CTRL_C_EVENT there, so it is never called)."""
    if os.name == "nt":
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            pid = int(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists, owned by someone else


def acquire_lock():
    path = git_path("brain-sync.lock")
    deadline = time.time() + LOCK_WAIT_S
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as fh:
                fh.write("%d %s\n" % (os.getpid(), datetime.now().isoformat(timespec="seconds")))
            return path
        except FileExistsError:
            pass
        try:
            age = time.time() - os.path.getmtime(path)
        except FileNotFoundError:
            continue  # released between the two calls: take it now
        except OSError:
            age = 0
        alive = _lock_owner_alive(path)
        if alive is False or (alive is None and age > LOCK_STALE_S) or age > LOCK_MAX_S:
            try:
                os.remove(path)  # left behind by a killed process
                continue
            except FileNotFoundError:
                continue
            except OSError:
                pass  # cannot remove it (permissions, a held handle): wait like any busy lock
        if time.time() >= deadline:
            return None
        time.sleep(0.5)


def release_lock(path):
    """Remove the lock only while it is still ours. A run that outlived LOCK_STALE_S may
    have had its lock taken over; deleting it then would let a third sync in alongside."""
    try:
        with open(path, encoding="utf-8") as fh:
            owner = fh.read().split()[0]
    except (OSError, IndexError):
        return
    if owner != str(os.getpid()):
        return
    try:
        os.remove(path)
    except OSError:
        pass


def record(outcome, detail, background):
    """Last outcome, inside .git/ (never committed). A background run has no audience,
    so the next foreground run reads this and repeats a failure out loud."""
    data = {
        "when": datetime.now().isoformat(timespec="seconds"),
        "host": HOST,
        "mode": "background" if background else "foreground",
        "outcome": outcome,
        "detail": detail,
    }
    try:
        with open(git_path("brain-sync-last.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except OSError:
        pass


def report_previous_background_failure():
    try:
        with open(git_path("brain-sync-last.json"), encoding="utf-8") as fh:
            last = json.load(fh)
    except (OSError, ValueError):
        return
    if last.get("mode") == "background" and last.get("outcome") not in ("ok", "nothing"):
        say(
            "AVISO: o sync em segundo plano de %s terminou em '%s': %s"
            % (last.get("when"), last.get("outcome"), last.get("detail"))
        )


# ---------------------------------------------------------------- the procedure


def preflight():
    """The current branch, or Refused. Runs before anything is committed."""
    for name, label in (
        ("rebase-merge", "rebase"),
        ("rebase-apply", "rebase"),
        ("MERGE_HEAD", "merge"),
    ):
        if os.path.exists(git_path(name)):
            raise Refused(
                "há um %s inacabado em %s. Termine-o (git status mostra como) ou desfaça com "
                "'git %s --abort'; nada foi commitado agora." % (label, BRAIN_DIR, label)
            )
    rc, out = git("diff", "--name-only", "--diff-filter=U", data=True)
    if rc == 0 and out:
        raise Refused(
            "há arquivos com conflito não resolvido em %s (%s); resolva e commite antes. "
            "Nada foi commitado agora." % (BRAIN_DIR, ", ".join(out.splitlines()))
        )
    if os.path.exists(git_path("index.lock")):
        raise Refused(
            "existe %s: outro git está rodando no vault ou um git morreu no meio. Se nenhum "
            "git estiver rodando, apague esse arquivo. Nada foi commitado agora."
            % git_path("index.lock")
        )
    rc, branch = git("symbolic-ref", "--short", "HEAD", data=True)
    if rc != 0 or not branch:
        raise Refused(
            "HEAD destacado em %s (nenhum branch ativo); rode 'git checkout main' lá. "
            "Nada foi commitado agora." % BRAIN_DIR
        )
    return branch


BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memory_bridge.py")
LINKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "link_memory.py")
LINK_TIMEOUT_S = (
    300  # local disk only; killed midway, a slug could sit between its backup and its link
)
# What the export may touch after link_memory: only the slugs it could not name, never a
# project it refused (see link_memory below).
ExportScope = namedtuple("ExportScope", "only skip")


def link_memory():
    """Make every slug's memory a link into the vault (link_memory.py --apply), BEFORE the
    export and the commit. Returns an ExportScope: the slugs link_memory left alone because it
    cannot name their project (the only ones the export may still copy) and the projects it
    refused (never written, whatever name the export gives a slug). None when it did not run.

    Since 2026-10-19 the vault folder IS Claude's memory on each PC, so there is no copy
    left to go stale. Here a slug opened since the last sync joins the vault on its own, and
    a project that cannot be linked safely (a note in a version the vault never had) is
    named in an AVISO on every sync, frozen until it is merged by hand: neither linked nor
    exported, because the export's newest-mtime-wins copy is what that refusal guards
    against. It runs after the fetch: a local version origin already has is old, not
    unpublished work, and is left behind instead of refusing the project."""
    if not os.path.isfile(LINKER) or not os.path.isdir(os.path.join(BRAIN_DIR, "claude-memory")):
        return None
    rc, out = _run([sys.executable, LINKER, "--apply"], timeout=LINK_TIMEOUT_S)
    lines = out.splitlines()
    if rc not in (0, 1) or not any(l.startswith("aplicado:") for l in lines):
        say(
            "AVISO: memória do Claude não ligada ao brain (%s); nenhuma memória exportada neste sync."
            % last_line(out, "rc=%d" % rc)
        )
        return ExportScope(set(), set())  # which projects were refused is unknown: export none
    linked, refused, kept, left_alone, problem, current = [], set(), {}, set(), False, None
    for line in lines:
        if not line.startswith(" "):
            problem = line.startswith(("RECUSADO", "ERRO"))
            current = line[3:].split(" -> ")[0] if line.startswith("== ") else None
        if current and line.startswith("== "):
            linked.append(current)
        elif current and line.startswith("   já publicada antes"):
            kept.setdefault(current, []).append(line.rsplit(": ", 1)[-1])
        elif line.startswith(("RECUSADO ", "ERRO ")):
            refused.add(line.split(" ", 1)[1].split(":")[0])
        elif line.startswith("pulado: "):
            left_alone.add(line[len("pulado: ") :].split(" (")[0])
        elif line.startswith("Pastas substituídas"):
            say("memória: " + line.strip())
        if problem:
            say("AVISO (memória): " + line.strip())
    for name in linked:
        if name not in refused:
            say(
                "memória de %s ligada ao brain%s"
                % (
                    name,
                    ""
                    if name not in kept
                    else "; versões locais que o brain já tinha ficaram guardadas fora dele: "
                    + ", ".join(kept[name]),
                )
            )
    return ExportScope(left_alone, refused)


def export_memory(scope=None):
    """Mirror Claude's memory (~/.claude/projects/*/memory) into the vault BEFORE the commit:
    since link_memory, only what `scope` allows (None: every slug not linked).

    Only /end-session used to export. A session closed without it (the SessionEnd hook,
    the common case) left edits in ~/.claude; after the next pull, git checkout gave the
    vault copy a fresh mtime and the import's newer-wins guard overwrote the local edit.
    Exported and committed first, the same note edited on both PCs is a git conflict,
    named in the CONFLITO line, and the import never runs over unexported work."""
    if not os.path.isfile(BRIDGE):
        return
    cmd = [sys.executable, BRIDGE, "export", "--no-host-warn"]  # hosts: checked after the pull
    if scope is not None:
        cmd += ["--only", ",".join(sorted(scope.only))]
        for name in sorted(scope.skip):
            cmd += ["--skip-project", name]
    rc, out = _run(cmd, timeout=NETWORK_TIMEOUT_S)
    if rc != 0:
        say(
            "AVISO: memória do Claude não exportada (%s); o resto do sync segue."
            % last_line(out, "rc=%d" % rc)
        )
        return
    relay_bridge_warnings(out)


def relay_bridge_warnings(out):
    for line in out.splitlines():
        line = line.strip()
        if line.startswith(
            "[memory-bridge] "
        ):  # every bridge line has it; unstripped, none ever matched
            line = line[len("[memory-bridge] ") :]
        if line.startswith(("PROTECTED", "WARN")):
            say("AVISO (memória): " + line)


def has_the_fetched_remote(branch):
    """HEAD contains what the fetch brought, so the disk holds the other PC's files: true after
    the rebase (even if the push then failed), false when it conflicted, was refused or got stuck."""
    return git("merge-base", "--is-ancestor", "origin/" + branch, "HEAD")[0] == 0


def warn_outdated_hosts():
    """Name the other PCs still on an older bridge, read from the vault AS PULLED.

    The export runs between the fetch and the rebase, so its disk may still hold another
    PC's host file from weeks ago. 2026-10-26: the Windows PC came back after a month, its
    disk had the Mac's file from 25/09 and the first sync said "runs bridge v5" about a Mac
    on v7 since 19/10; a host file that arrived WITH the pull was only seen one sync later."""
    if not os.path.isfile(BRIDGE):
        return
    rc, out = _run([sys.executable, BRIDGE, "hosts"], timeout=NETWORK_TIMEOUT_S)
    if rc == 0:
        relay_bridge_warnings(out)


def commit_local(project, date):
    """Commit everything local. The project's own logs go first, in a commit whose name
    says exactly what is inside it; the rest (notes, other projects' auto-logs, memory)
    in a second one, so nothing is ever left untracked."""
    made = []

    def add(*paths):
        rc, out = git("add", *paths)
        if (
            rc != 0
        ):  # e.g. an index.lock that appeared meanwhile: never read "nothing staged" as "nothing to do"
            raise CommitFailed(last_line(out, "git add falhou"))

    def commit(message, label):
        rc, out = git("commit", "-q", "-m", message)
        if rc != 0:  # e.g. no user.name on this machine: stop here, say why
            raise CommitFailed(last_line(out, "git commit falhou"))
        made.append(label)

    if project and os.path.isdir(os.path.join(BRAIN_DIR, "logs", project)):
        add("--", "logs/" + project)
        if git("diff", "--cached", "--quiet")[0] != 0:
            commit(
                "log(%s): %s" % (project, date or datetime.now().strftime("%Y-%m-%d")),
                "log(%s)" % project,
            )
    add("-A")
    if git("diff", "--cached", "--quiet")[0] != 0:
        commit("chore(vault): sync de %s" % HOST, "chore(vault)")
    return made


def commit_late_writes():
    """A Claude session writes its memory straight into the vault (see link_memory), so a
    note can land after commit_local, and git refuses to rebase over an unstaged change."""
    try:
        commit_local(None, None)
    except CommitFailed:
        pass  # the rebase that follows names the problem


def dirty():
    rc, out = git("status", "--porcelain", data=True)
    return rc == 0 and bool(out.strip())


def ignored_project_logs(project):
    """Files under logs/<project> that .gitignore keeps out of every sync, silently otherwise."""
    if not project:
        return []
    rc, out = git("status", "--porcelain", "--ignored", "--", "logs/" + project, data=True)
    return [l[3:] for l in out.splitlines() if l.startswith("!! ")] if rc == 0 else []


def ignored_files_the_rebase_would_overwrite(branch):
    """Local ignored files that the incoming commits track with DIFFERENT content.

    git treats ignored files as expendable: when the other PC starts tracking a path this
    PC ignores, the rebase replaces the local file without a word. Same bytes (after the
    vault's eol rules, which hash-object applies) lose nothing and are not reported."""
    rc, out = git("ls-files", "-z", "--others", "--ignored", "--exclude-standard", data=True)
    ignored = set(filter(None, out.split("\0"))) if rc == 0 else set()
    if not ignored:
        return []
    rc, out = git(
        "diff", "-z", "--name-only", "--diff-filter=AM", "HEAD", "origin/" + branch, data=True
    )
    incoming = [p for p in out.split("\0") if p in ignored] if rc == 0 else []
    clobbered = []
    for path in incoming:
        _, local = git("hash-object", "--", path, data=True)
        _, remote = git("rev-parse", "origin/%s:%s" % (branch, path), data=True)
        if local != remote:
            clobbered.append(path)
    return clobbered


def conflicted_files():
    rc, out = git("diff", "--name-only", "--diff-filter=U", data=True)
    return [f for f in out.splitlines() if f] if rc == 0 else []


def rebase_open():
    return os.path.exists(git_path("rebase-merge")) or os.path.exists(git_path("rebase-apply"))


def fetch(branch):
    """None, or why origin could not be reached."""
    rc, out = git("fetch", "-q", "origin", branch, timeout=NETWORK_TIMEOUT_S)
    return None if rc == 0 else last_line(out, "git fetch falhou")


def pull(branch, fetched=False):
    """'ok', ('conflict', files), ('offline', reason) or ('stuck', reason).

    Network and merge are separate steps on purpose: only the fetch has a timeout. A
    rebase killed midway leaves rebase-merge/ and an index.lock behind (reproduced), so
    the rebase runs to completion and is aborted cleanly when it conflicts."""
    if not fetched:
        reason = fetch(branch)
        if reason:
            return ("offline", reason)
    clobbered = ignored_files_the_rebase_would_overwrite(branch)
    if clobbered:
        return ("clobber", clobbered)
    for last_try in (False, True):
        commit_late_writes()
        rc, out = git("rebase", "-q", "origin/" + branch)
        if rc == 0:
            return "ok"
        files = conflicted_files()
        if rebase_open():
            arc, aout = git("rebase", "--abort")
            if arc != 0 or rebase_open():
                return (
                    "stuck",
                    "o rebase não pôde ser desfeito (%s). Seus commits estão no reflog. Em %s: "
                    "se nenhum git estiver rodando, apague .git/index.lock e rode 'git rebase --abort'."
                    % (last_line(aout, "rebase --abort falhou"), BRAIN_DIR),
                )
        if files:
            return ("conflict", files)
        if last_try or not dirty():  # dirty: one more note landed between the commit and the rebase
            break
    return ("offline", last_line(out, "git rebase falhou"))


def push(branch):
    """'ok', 'race' (the other PC pushed first) or ('blocked'|'offline', reason)."""
    rc, out = git("push", "-q", "origin", branch, timeout=NETWORK_TIMEOUT_S)
    if rc == 0:
        return "ok"
    if any(m in out for m in RACE_MARKERS):
        return "race"
    if "remote rejected" in out or "hook declined" in out or "GH001" in out:
        return ("blocked", last_line(out, "o remoto recusou o push"))
    return ("offline", last_line(out, "git push falhou"))


def publish(branch, fetch_error=None):
    """fetch_error: why the fetch at the start of the sync failed (None: it worked, and the
    first pull rebases onto what it fetched instead of waiting on the network again)."""
    if fetch_error:
        return ("offline", fetch_error)
    result = pull(branch, fetched=True)
    if result != "ok":
        return result
    pushed = push(branch)
    if pushed == "race":  # pull again once, then give up until the next sync
        result = pull(branch)
        if result != "ok":
            return result
        pushed = push(branch)
        if pushed == "race":
            return (
                "offline",
                "o outro PC publicou duas vezes durante este sync; o próximo sync envia",
            )
    return pushed


def sync(project=None, date=None, background=False):
    if not os.path.isdir(BRAIN_DIR):
        say("vault não encontrado em %s, pulando" % BRAIN_DIR)
        return
    if git("rev-parse", "--git-dir")[0] != 0:
        say("%s não é repo git, pulando" % BRAIN_DIR)
        return
    has_remote = git("remote", "get-url", "origin")[0] == 0
    if has_remote and os.environ.get("BRAIN_LOCAL_ONLY") == "1":
        # Set by install.py on the work notebook: its logs and memory never leave the disk,
        # even when a vault cloned from elsewhere arrives with a remote.
        say(
            "AVISO: o vault tem remote 'origin', mas BRAIN_LOCAL_ONLY=1: nada foi buscado nem "
            'enviado. Para tirar o aviso: git -C "%s" remote remove origin' % BRAIN_DIR
        )
        has_remote = False
    lock = acquire_lock()
    if not lock:
        say(
            "outro sync em andamento há mais de %ss; nada feito agora (o próximo sync leva tudo)"
            % LOCK_WAIT_S
        )
        record("locked", "lock ocupado", background)
        return
    try:
        if not background:
            report_previous_background_failure()
        try:
            branch = preflight()
            fetch_error = fetch(branch) if has_remote else None
            export_memory(link_memory())
            made = commit_local(project, date)
        except Refused as e:
            say("RECUSADO: %s" % e)
            record("refused", str(e), background)
            return
        except CommitFailed as e:
            detail = "não consegui commitar em %s (%s); nada foi enviado." % (BRAIN_DIR, e)
            say("ERRO: " + detail)
            record("refused", detail, background)
            return
        ignored = ignored_project_logs(project)
        if ignored:
            say(
                "AVISO: %d arquivo(s) em logs/%s estão no .gitignore e não sincronizam: %s"
                % (len(ignored), project, ", ".join(ignored))
            )
        if not has_remote:
            say(
                "sem remote 'origin'; %s"
                % ("commit local: " + ", ".join(made) if made else "nada a commitar")
            )
            record("ok", "sem remote", background)
            warn_outdated_hosts()  # no remote: this disk is all there is
            return
        result = publish(branch, fetch_error)
        if result == "ok":
            say(
                "brain publicado em origin/%s%s"
                % (branch, " (" + ", ".join(made) + ")" if made else "")
            )
            record("ok", ", ".join(made) or "nada novo", background)
        elif result[0] == "conflict":
            files = ", ".join(result[1])
            detail = (
                "os dois PCs editaram %s. Seus commits locais estão salvos e o repo ficou limpo. "
                "Para resolver: cd %s && git pull --rebase origin %s, edite o arquivo, "
                "git add <arquivo> && git rebase --continue && git push origin %s"
                % (files, BRAIN_DIR, branch, branch)
            )
            say("CONFLITO: " + detail)
            record("conflict", detail, background)
        elif result[0] == "clobber":
            files = ", ".join(result[1])
            detail = (
                "o outro PC passou a versionar %s, que aqui está no .gitignore e tem conteúdo "
                "diferente; o rebase apagaria a versão local sem aviso. Nada foi integrado. Em %s: "
                "mova o arquivo local para fora do vault (ou junte o conteúdo) e rode o sync de novo."
                % (files, BRAIN_DIR)
            )
            say("RECUSADO: " + detail)
            record("refused", detail, background)
        elif result[0] == "stuck":
            say("ERRO: " + result[1])
            record("stuck", result[1], background)
        elif result[0] == "blocked":
            detail = (
                "o remoto recusou o push de propósito (%s). Não é rede: algum commit local precisa "
                "ser revisto (arquivo grande? regra do repositório?). Commits locais salvos."
                % result[1]
            )
            say("BLOQUEADO: " + detail)
            record("blocked", detail, background)
        else:
            detail = "%s. Commits locais salvos; o próximo sync envia." % result[1]
            say("offline ou sem acesso ao remoto: " + detail)
            record("offline", detail, background)
        if not fetch_error and has_the_fetched_remote(branch):  # even when the push did not go
            warn_outdated_hosts()
    finally:
        release_lock(lock)


def setup_sync():
    """Keep ~/claude-code-setup (what ~/.claude/scripts and the sync skills LINK to, so what
    runs IS this checkout) equal on both PCs. Clean and behind: fast-forward. Uncommitted or
    unpushed work: say so and touch nothing, because the other PC cannot see it yet.

    Why (2026-09-26): the Mac shipped this script and bridge v5 on 09-25 and the Windows PC
    kept running v4, rewriting the shared manifest, until someone noticed; and a fix made
    straight in ~/.claude on Windows never reached the repo, so the Mac's next version
    would have undone it."""
    if not os.path.isdir(os.path.join(SETUP_DIR, ".git")):
        return

    def sgit(*args, **kw):
        return _run(["git", "-c", "core.quotepath=false", "-C", SETUP_DIR, *args], **kw)

    rc, out = sgit("fetch", "-q", "origin", timeout=NETWORK_TIMEOUT_S)
    fetched = rc == 0
    _, dirty = sgit("status", "--porcelain", data=True)
    dirty = [l[3:] for l in dirty.splitlines() if l.strip()]
    rc_a, ahead = sgit("rev-list", "--count", "@{u}..HEAD", data=True)
    rc_b, behind = sgit("rev-list", "--count", "HEAD..@{u}", data=True)
    ahead = int(ahead) if rc_a == 0 and ahead.isdigit() else 0
    behind = int(behind) if rc_b == 0 and behind.isdigit() else 0
    name = "setup: "
    if dirty:
        print(
            name + "AVISO: %d arquivo(s) não commitado(s) em %s (%s). Os scripts e skills de sync "
            "em uso SÃO esses arquivos: commite e dê push para a outra máquina receber."
            % (len(dirty), SETUP_DIR, ", ".join(dirty[:5]) + (" ..." if len(dirty) > 5 else "")),
            flush=True,
        )
    if ahead:
        print(
            name
            + 'AVISO: %d commit(s) não enviado(s) em %s; rode: git -C "%s" push'
            % (ahead, SETUP_DIR, SETUP_DIR),
            flush=True,
        )
    if behind and not dirty and not ahead:
        rc, out = sgit("merge", "-q", "--ff-only", "@{u}")
        if rc == 0:
            print(name + "atualizado com %d commit(s) da outra máquina." % behind, flush=True)
        else:
            print(
                name
                + "AVISO: não consegui atualizar %s (%s)"
                % (SETUP_DIR, last_line(out, "merge falhou")),
                flush=True,
            )
    elif behind:
        print(
            name + "AVISO: a outra máquina publicou %d commit(s) do setup, mas há trabalho local; "
            'integre à mão: git -C "%s" pull --rebase' % (behind, SETUP_DIR),
            flush=True,
        )
    if not fetched:
        print(name + "sem acesso ao remoto agora; comparado com o último fetch.", flush=True)


def spawn_background(project=None):
    """Detach a `sync --background` and return at once, so closing a session never waits
    on the network. Output goes to BG_LOG; the outcome also lands in .git/brain-sync-last.json."""
    cmd = [sys.executable, os.path.abspath(__file__), "sync", "--background"]
    if project:
        cmd += ["--project", project]
    os.makedirs(os.path.dirname(BG_LOG), exist_ok=True)
    with open(BG_LOG, "a", encoding="utf-8") as log:
        log.write("\n[%s] %s\n" % (datetime.now().isoformat(timespec="seconds"), " ".join(cmd[2:])))
        log.flush()
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "close_fds": True}
        if os.name != "nt":
            kwargs["start_new_session"] = (
                True  # survives the parent (the Claude Code session) exiting
            )
            subprocess.Popen(cmd, **kwargs)  # the child keeps its own copy of the log handle
            return
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, plus CREATE_BREAKAWAY_FROM_JOB so a
        # job object around the Claude Code session cannot take the sync down with it. A job
        # that forbids breakaway makes CreateProcess fail: then start without that flag.
        detached = 0x00000008 | 0x00000200
        try:
            subprocess.Popen(cmd, creationflags=detached | 0x01000000, **kwargs)
        except OSError:
            subprocess.Popen(cmd, creationflags=detached, **kwargs)


def main(argv):
    args = argv[1:]
    cmd = args[0] if args else "sync"

    def opt(name):
        return (
            args[args.index(name) + 1]
            if name in args and args.index(name) + 1 < len(args)
            else None
        )

    if cmd == "sync":
        sync(project=opt("--project"), date=opt("--date"), background="--background" in args)
    elif cmd == "sync-bg":
        spawn_background(project=opt("--project"))
    elif cmd == "setup-sync":
        setup_sync()
    else:
        say(
            "comando desconhecido %r; use: sync [--project N --date D] | sync-bg [--project N] | setup-sync"
            % cmd
        )
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Exception as e:  # noqa: BLE001 - never break the caller
        say("ERRO (ignorado): %s" % e)
    sys.exit(0)
