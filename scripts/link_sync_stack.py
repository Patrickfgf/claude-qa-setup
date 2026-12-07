#!/usr/bin/env python3
"""link_sync_stack.py — make ~/.claude/scripts and the sync skills LINKS into this repo.

Linked: scripts/, skills/resume/, skills/end-session/ (junction on Windows, symlink on
macOS/Linux). What runs is then this checkout: editing an installed file edits the repo,
`git status` shows it, and /resume (brain_sync.py setup-sync) fast-forwards it to what the
other PC published.

Why (2026-09-26): with copies, a fix made straight in ~/.claude/skills/end-session on the
Windows PC never reached the repo, and the Mac's next version would have undone it; and
the Mac shipped a new sync on 09-25 that the Windows PC did not run until someone noticed.

Safety: an installed copy that DIFFERS from the repo (a file edited or added only there;
__pycache__ and line endings do not count) is refused and listed, untouched. --force moves
it to ~/.claude/backups/link-<stamp>/ first. Identical copies go to the same backup. A
backup never stays inside skills/ (Claude Code would load it as a second skill), and
nothing is ever deleted.

Usage:  python link_sync_stack.py [--force]        (exit 1 when something was refused)
Env overrides (for testing): CLAUDE_DIR, BRAIN_SETUP_DIR.
"""

import os
import shutil
import sys
from datetime import datetime

LINKED = ("scripts", os.path.join("skills", "resume"), os.path.join("skills", "end-session"))
IGNORED_DIRS = {"__pycache__"}

_HERE = os.path.dirname(os.path.realpath(__file__))
SETUP_DIR = os.environ.get("BRAIN_SETUP_DIR") or os.path.dirname(_HERE)
CLAUDE_DIR = os.environ.get("CLAUDE_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
BACKUP_DIR = os.path.join(CLAUDE_DIR, "backups", "link-" + datetime.now().strftime("%Y%m%d-%H%M%S"))

for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if _reconf is not None:
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def is_link(path):
    if os.path.islink(path) or getattr(os.path, "isjunction", lambda _: False)(path):
        return True
    # Python < 3.12 on Windows has no isjunction and islink() is False for a junction: read
    # the reparse-point attribute, or a linked dir looks like a plain one and gets "backed up".
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _files(root):
    """Relative paths of every file under root, skipping __pycache__."""
    out = set()
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in IGNORED_DIRS]
        for f in files:
            if not f.endswith(".pyc"):
                out.add(os.path.relpath(os.path.join(d, f), root))
    return out


def _content(path):
    with open(path, "rb") as fh:
        return fh.read().replace(b"\r\n", b"\n")  # a CRLF checkout is the same file


def drift(installed, repo):
    """Files in the installed copy that the repo does not have, or has with other content."""
    differing = []
    for rel in sorted(_files(installed)):
        theirs = os.path.join(repo, rel)
        if not os.path.isfile(theirs) or _content(os.path.join(installed, rel)) != _content(theirs):
            differing.append(rel.replace(os.sep, "/"))
    return differing


def make_link(src, dst):
    if os.name == "nt":
        import _winapi  # a junction needs no admin rights and no Developer Mode
        _winapi.CreateJunction(src, dst)
    else:
        os.symlink(src, dst, target_is_directory=True)


def remove_link(path):
    """Remove only the link itself, never what it points to."""
    if os.path.islink(path):
        os.unlink(path)
    else:
        os.rmdir(path)  # a junction: RemoveDirectory drops the reparse point, not the target


def link_one(rel, force):
    """True when rel ends up linked (or there is nothing to link), False when refused."""
    src = os.path.join(SETUP_DIR, rel)
    dst = os.path.join(CLAUDE_DIR, rel)
    shown = "~/.claude/" + rel.replace(os.sep, "/")
    if not os.path.isdir(src):
        print("pulado: %s não existe no repo (%s)" % (rel, src))
        return True
    if is_link(dst):
        if same_path(dst, src):
            print("ok: %s já ligado -> %s" % (shown, src))
            return True
        remove_link(dst)
        print("religado: %s apontava para outro lugar" % shown)
    elif os.path.isdir(dst):
        differing = drift(dst, src)
        if differing and not force:
            print("RECUSADO: %s tem %d arquivo(s) diferente(s) do repo: %s. Leve o que importa para %s "
                  "(e commite), ou rode com --force para mover a cópia para %s."
                  % (shown, len(differing), ", ".join(differing), src, BACKUP_DIR))
            return False
        backup = os.path.join(BACKUP_DIR, rel)
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        shutil.move(dst, backup)
        print("backup: %s -> %s%s" % (shown, backup, " (tinha diferenças: %s)" % ", ".join(differing) if differing else ""))
    elif os.path.exists(dst):
        print("RECUSADO: %s existe e não é pasta; resolva à mão." % shown)
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    make_link(src, dst)
    print("ligado: %s -> %s" % (shown, src))
    return True


def main(argv):
    force = "--force" in argv[1:]
    results = [link_one(rel, force) for rel in LINKED]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
