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

The work account comes with skills of its own, and those are never touched (2026-12-07):
  - a skill the claude.ai account syncs (~/.claude/skills/synced/<bucket>/<name>) or the
    organization installs (/etc/claude-code/.claude/skills/<name>) with the name of one of
    ours makes us refuse ours, so the account's keeps its name;
  - a link that points somewhere else is replaced only when it is broken or points into
    another checkout of this stack (a moved clone). Any other link is refused, untouched;
    --force removes only the link, never what it points to.

Usage:  python link_sync_stack.py [--force]        (exit 1 when something was refused)
Env overrides (for testing): CLAUDE_DIR, BRAIN_SETUP_DIR, CLAUDE_MANAGED_SKILLS_DIR.
"""

import os
import re
import shutil
import sys
from datetime import datetime

LINKED = ("scripts", os.path.join("skills", "resume"), os.path.join("skills", "end-session"))
IGNORED_DIRS = {"__pycache__"}
SKILL_NAME = re.compile(r"""^name:\s*["']?([^"'\r\n]+?)["']?\s*$""", re.M)

_HERE = os.path.dirname(os.path.realpath(__file__))
SETUP_DIR = os.environ.get("BRAIN_SETUP_DIR") or os.path.dirname(_HERE)
CLAUDE_DIR = os.environ.get("CLAUDE_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
MANAGED_SKILLS_DIR = (
    os.environ.get("CLAUDE_MANAGED_SKILLS_DIR") or "/etc/claude-code/.claude/skills"
)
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


def _frontmatter_name(skill_md):
    """The name: of a SKILL.md frontmatter, or None."""
    try:
        with open(skill_md, encoding="utf-8", errors="replace") as fh:
            text = fh.read(8192)
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    found = SKILL_NAME.search(text[3 : end if end != -1 else len(text)])
    return found.group(1).strip() if found else None


def _skill_names(root):
    """Folder names and frontmatter names of the skills up to two levels under root."""
    names = set()
    if not os.path.isdir(root):
        return names
    for dirpath, dirs, files in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        level = 0 if rel == os.curdir else rel.count(os.sep) + 1
        if level >= 2:
            dirs[:] = []
        if level >= 1 and "SKILL.md" in files:
            names.add(os.path.basename(dirpath))
            name = _frontmatter_name(os.path.join(dirpath, "SKILL.md"))
            if name:
                names.add(name)
    return names


def org_skill_names(claude_dir=None):
    """Names of the skills the claude.ai account syncs and the organization installs."""
    synced = os.path.join(claude_dir or CLAUDE_DIR, "skills", "synced")
    return _skill_names(synced) | _skill_names(MANAGED_SKILLS_DIR)


def replaceable_link(dst, rel):
    """True when the link at dst is broken or points at rel inside another checkout of this
    stack (a clone that moved): replacing it then takes nothing from anyone."""
    target = os.path.realpath(dst)
    if not os.path.exists(target):
        return True
    root = target
    for _ in rel.split(os.sep):
        root = os.path.dirname(root)
    return os.path.isfile(os.path.join(root, "scripts", "link_sync_stack.py"))


def link_one(rel, force):
    """True when rel ends up linked (or there is nothing to link), False when refused."""
    src = os.path.join(SETUP_DIR, rel)
    dst = os.path.join(CLAUDE_DIR, rel)
    shown = "~/.claude/" + rel.replace(os.sep, "/")
    if not os.path.isdir(src):
        print("pulado: %s não existe no repo (%s)" % (rel, src))
        return True
    name = os.path.basename(rel) if os.path.dirname(rel) == "skills" else None
    if name and name in org_skill_names():
        if is_link(dst) and same_path(dst, src):
            remove_link(dst)  # ours, from an earlier install: give the name back
            print("desligado: %s (o nosso link)" % shown)
        print(
            "RECUSADO: a conta ou a organização já tem uma skill '%s' (skills/synced ou "
            "/etc/claude-code); ela fica com o nome e a nossa não foi ligada." % name
        )
        return False
    if is_link(dst):
        if same_path(dst, src):
            print("ok: %s já ligado -> %s" % (shown, src))
            return True
        if not force and not replaceable_link(dst, rel):
            print(
                "RECUSADO: %s é um link para %s, fora deste setup; não mexi. --force remove só "
                "o link, nunca o destino." % (shown, os.path.realpath(dst))
            )
            return False
        remove_link(dst)
        print("religado: %s apontava para outro lugar" % shown)
    elif os.path.isdir(dst):
        differing = drift(dst, src)
        if differing and not force:
            print(
                "RECUSADO: %s tem %d arquivo(s) diferente(s) do repo: %s. Leve o que importa para %s "
                "(e commite), ou rode com --force para mover a cópia para %s."
                % (shown, len(differing), ", ".join(differing), src, BACKUP_DIR)
            )
            return False
        backup = os.path.join(BACKUP_DIR, rel)
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        shutil.move(dst, backup)
        print(
            "backup: %s -> %s%s"
            % (shown, backup, " (tinha diferenças: %s)" % ", ".join(differing) if differing else "")
        )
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
