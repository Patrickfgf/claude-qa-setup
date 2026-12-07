#!/usr/bin/env python3
"""link_memory.py — make every ~/.claude/projects/<slug>/memory a LINK into the vault.

The target is ~/obsidian-brain/claude-memory/<ProjectName>/. Claude then reads and writes
the vault folder itself: there is ONE physical copy of each project's memory, and the
vault's git (brain_sync.py) is the only channel between PCs.

Why (2026-10-19): eight sync failures in ten weeks had one cause. The same memory
travelled through two git channels (the project repo, where notes-app-ai kept it, and
the vault), joined by memory_bridge.py copying file by file with the mtime as the only
arbiter. git rewrites mtimes, the copy never deleted, and every extra slug was one more
writer. The last one: an import wrote memory identical to origin/main into the repo's
working tree before the repo was pulled, and git refused the whole pull, CVs included.
A link has no copy to go stale, no mtime to trust and no deletion to propagate.

The name is stricter than memory_bridge.stable_name, because a link SHARES a folder where
the bridge only copied into one: the cwd comes from the newest transcript when it
slugifies back to the slug (a cd during a session names another folder), else from
walking the filesystem along the slug; the name is that cwd's .brain-project marker, or
its basename when the cwd is itself a repo root. Anything else is left alone: a dead
worktree known only through an alias folder the bridge once created, a generic subfolder
("docs", "deploy") two repos would share, a name the vault reserves or Windows rejects.

Per project (every slug whose name resolves to it, decided together; names compared
without case, as APFS and NTFS do):
  - a .md only on a local side ....... copied into the vault (nothing is overwritten)
  - a .md only in the vault .......... normal: the vault is the source
  - same name, same content .......... nothing to do (CRLF vs LF counts as the same)
  - same name, different content ..... REFUSED: the whole project stays untouched and the
                                       files are listed, to be merged by hand
  - ...unless the local version is one the vault's git already has (any branch, the
    remote's included): it is an OLD version, not unpublished work, and the vault's
    stands. A local-only note the vault once had was deleted there and is not copied back.
  - no vault folder yet .............. adopted: the local files become the vault folder
  - refused as well: a memory folder holding anything but .md notes (it would survive
    only in the backup), a slug already linked to ANOTHER project's vault folder (its
    .brain-project changed), a broken link whose project left the vault.
Then each slug's memory becomes the link. A real folder is renamed (atomic: it moves
whole or not at all) to ~/.claude/backups/memory-link-<stamp>/<slug>/memory, and put
back if the link cannot be made; notes a still-open session wrote after the plan are
copied into the vault from there. A link elsewhere (the old setup-memory.sh link into a
repo) is only unlinked, never what it points to.

Usage:  python link_memory.py [--apply]     (dry run without --apply; exit 1 when refused)
Env overrides (for testing): CLAUDE_DIR, BRAIN_DIR.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import unicodedata
from collections import namedtuple
from datetime import datetime

import memory_bridge as mb
from link_sync_stack import _content, is_link, make_link, remove_link, same_path

BACKUP_DIR = os.path.join(mb.CLAUDE_DIR, "backups", "memory-link-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
JUNK = {".DS_Store", "Thumbs.db", "desktop.ini"}
WINDOWS_BAD_CHARS = set('<>:"/\\|?*')
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {"%s%d" % (p, i) for p in ("COM", "LPT") for i in range(1, 10)}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # run from a console-less background sync

ACTIONS = {
    "linked": "já ligado",
    "dangling": "religar (link quebrado)",
    "link-elsewhere": "religar",
    "folder": "backup + ligar",
    "missing": "ligar",
}


def key(name):
    """One spelling per name: APFS and NTFS ignore case, and git on Windows (NFC) and macOS
    (NFD) spell accents differently."""
    return unicodedata.normalize("NFC", name).casefold()


def short(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def valid_name(name):
    return bool(name) and name not in mb.RESERVED_MEM_ENTRIES and not name.startswith(".") \
        and not name.endswith((" ", ".")) and not any(c in WINDOWS_BAD_CHARS or ord(c) < 32 for c in name) \
        and name.split(".")[0].upper() not in WINDOWS_DEVICES


def resolve(slug_dir):
    """(project name, None) or (None, why it was left alone)."""
    slug = mb._basename(slug_dir)
    cwd = mb.cwd_for_slug(slug_dir)
    if cwd and mb._slugify(cwd).strip("-") != slug.strip("-"):
        cwd = None
    cwd = cwd or mb.guess_cwd_from_slug(slug)
    if not cwd or not os.path.isdir(cwd):
        return None, "pasta do projeto não encontrada"
    name = mb.marker_name(cwd)
    if not name:
        if not os.path.exists(os.path.join(cwd, ".git")):
            return None, "sem .brain-project e a pasta não é raiz de repo"
        name = mb._basename(cwd)
    if not valid_name(name):
        return None, "nome inválido para o vault: %r" % name
    return name, None


def published_versions(name):
    """{key(file): {blob id}} of every version the vault's git has held for the notes of
    claude-memory/<name>/, on any ref (brain_sync fetches first, so origin's count). Empty
    when the vault is not a git repo: then every difference stays a conflict."""
    folder = "claude-memory/" + name
    try:
        # --full-history: a merge TREESAME to its first parent would hide its side branch
        p = subprocess.run(["git", "-C", mb.BRAIN_DIR, "log", "--all", "--full-history", "--no-renames", "-z", "--format=",
                            "--raw", "--no-abbrev", "--", ":(icase)%s/" % folder],
                           stdin=subprocess.DEVNULL, capture_output=True, creationflags=NO_WINDOW)
    except OSError:
        return {}
    if p.returncode != 0:
        return {}
    versions = {}
    tokens = p.stdout.decode("utf-8", "replace").split("\0")
    for meta, path in zip(tokens, tokens[1:]):
        meta = meta.strip()
        parent, _, file = path.rpartition("/")
        if not meta.startswith(":") or key(parent) != key(folder):
            continue  # not a raw entry, or a file in a subfolder
        for blob in meta.split()[2:4]:
            if blob.strip("0"):
                versions.setdefault(key(file), set()).add(blob)
    return versions


def blob_id(content):
    """The id git gives these bytes. content comes LF-normalized from _content, as the
    vault stores it (eol=lf), so a CRLF copy of a published version is recognized."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


def notes(directory):
    """{key: path} of the .md notes in a memory folder."""
    return {key(f): os.path.join(directory, f) for f in mb._md_files(directory)}


def extras(directory):
    """Entries of a memory folder that are not .md notes (subfolders included)."""
    return sorted(n for n in os.listdir(directory)
                  if n not in JUNK and not (n.endswith(".md") and os.path.isfile(os.path.join(directory, n))))


def group_slugs():
    """([(vault name, [slug dirs])], [(slug, why) left alone]). A slug left alone is listed
    only when it holds notes: an empty dead slug is noise, not news."""
    in_vault = {key(e): e for e in os.listdir(mb.MEM_DIR) if mb._is_project_dir(e)}
    groups, skipped = {}, []
    for slug_dir in mb.iter_slug_dirs():
        try:
            name, why = resolve(slug_dir)
        except Exception as e:  # noqa: BLE001 - one odd transcript must not stop every project
            name, why = None, "erro ao ler: %s: %s" % (type(e).__name__, e)
        if not name:
            if mb._md_files(os.path.join(slug_dir, "memory")):
                skipped.append((mb._basename(slug_dir), why))
            continue
        name = in_vault.get(key(name), name)
        groups.setdefault(key(name), (name, []))[1].append(slug_dir)
    return sorted(groups.values()), skipped


def slug_state(slug_dir, vault):
    mem = os.path.join(slug_dir, "memory")
    if is_link(mem):
        if not os.path.exists(mem):
            return "dangling"
        if same_path(mem, vault):
            return "linked"
        return "other-project" if mb._linked_into_vault(mem) else "link-elsewhere"
    if os.path.isdir(mem):
        return "folder"
    return "not-a-folder" if os.path.lexists(mem) else "missing"


Plan = namedtuple("Plan", "additions conflicts blockers old seen")


def plan_project(name, vault, states):
    """What linking this project means, decided before anything moves:
      additions {key: source path}  notes to copy into the vault
      conflicts {file: [[side, ...], ...]}  per version, the sides that hold it ("vault" or a slug)
      blockers  [text]
      old       [file]  local versions the vault's git already has (stale, or deleted there)
      seen      {slug: {key: content}}  each local side as read now (see reconcile_late)"""
    sides = {"vault": notes(vault)}
    blockers = []
    for slug_dir, state in states.items():
        slug, mem = mb._basename(slug_dir), os.path.join(slug_dir, "memory")
        if state == "other-project":
            blockers.append("%s está ligado a %s, mas o nome agora resolve para %s: confira o .brain-project."
                            % (slug, short(os.path.realpath(mem)), name))
        elif state == "not-a-folder":
            blockers.append("%s/memory existe e não é pasta nem link: resolva à mão." % slug)
        elif state in ("folder", "link-elsewhere"):
            if state == "folder" and extras(mem):
                blockers.append("%s/memory tem o que não é nota .md (%s): ficaria só no backup."
                                % (slug, ", ".join(extras(mem))))
            sides[slug] = notes(mem)
    seen = {side: {k: _content(path) for k, path in files.items()} for side, files in sides.items()}

    additions, conflicts, old = {}, {}, []
    published = None  # git runs only for a project where some local side differs
    for k in sorted(set().union(*sides.values())):
        versions = {}
        for side in sides:
            if k in seen[side]:
                versions.setdefault(seen[side][k], []).append(side)
        in_vault = k in sides["vault"]
        if len(versions) == 1 and in_vault:
            continue
        shown = os.path.basename(next(files[k] for files in sides.values() if k in files))
        if published is None:
            published = published_versions(os.path.basename(vault))
        for content in [c for c, owners in versions.items()
                        if "vault" not in owners and blob_id(c) in published.get(k, ())]:
            del versions[content]  # already in the vault's history: nothing unpublished in it
            if shown not in old:
                old.append(shown)
        if len(versions) > 1:
            conflicts[shown] = sorted(versions.values())
        elif versions and not in_vault:
            (owners,) = versions.values()
            additions[k] = sides[owners[0]][k]
    del seen["vault"]
    return Plan(additions, conflicts, blockers, old, seen)


def report_refusal(name, vault, slug_dirs, conflicts, blockers):
    print("RECUSADO %s: nada foi mexido neste projeto." % name)
    for text in blockers:
        print("   " + text)
    where = {mb._basename(s): os.path.join(s, "memory") for s in slug_dirs}
    where["vault"] = vault
    for f, groups in conflicts.items():
        print("   %s tem %d versões diferentes: %s" % (f, len(groups), " | ".join(", ".join(g) for g in groups)))
        print("      git diff --no-index \"%s\" \"%s\""  # PowerShell's diff compares the path strings
              % (os.path.join(where[groups[0][0]], f), os.path.join(where[groups[1][0]], f)))
    if conflicts:
        print("   Deixe no vault (%s) a versão certa de cada arquivo, copie-a por cima das versões locais "
              "listadas e rode de novo." % short(vault))


def reconcile_late(backup, vault, planned):
    """Notes written between the plan and the rename (a session still open): new ones are
    copied into the vault; the names returned differ from the vault's version. A note still
    as the plan read it (planned) was decided there: copied, left behind as an old version,
    or deleted from the vault on purpose."""
    in_vault = notes(vault)
    differing = []
    for k, path in notes(backup).items():
        content = _content(path)
        if planned.get(k) == content:
            continue
        if k not in in_vault:
            shutil.copy2(path, os.path.join(vault, os.path.basename(path)))
        elif content != _content(in_vault[k]):
            differing.append(os.path.basename(path))
    return differing


def link_slug(slug_dir, vault, state, planned):
    """Point slug_dir/memory at vault and return the late notes that differ (see
    reconcile_late). On failure the slug is put back as it was and OSError propagates."""
    mem = os.path.join(slug_dir, "memory")
    if state == "linked":
        return []
    if state in ("dangling", "link-elsewhere"):
        old = os.path.realpath(mem)
        remove_link(mem)
        try:
            make_link(vault, mem)
        except OSError:
            try:
                make_link(old, mem)
            except OSError:
                pass
            raise
        return []
    if state == "folder":
        backup = os.path.join(BACKUP_DIR, mb._basename(slug_dir), "memory")
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        os.rename(mem, backup)  # atomic: a file held open (Windows) fails it with nothing moved
        try:
            make_link(vault, mem)
        except OSError as e:
            try:
                os.rename(backup, mem)
            except OSError:
                raise OSError("%s; a pasta original ficou em %s" % (e, backup))
            raise
        return reconcile_late(backup, vault, planned)
    make_link(vault, mem)
    return []


def apply_project(name, vault, states, plan):
    """Copy the additions, then link every slug; return the problems found (empty = ok)."""
    try:
        os.makedirs(vault, exist_ok=True)
        for path in plan.additions.values():
            shutil.copy2(path, os.path.join(vault, os.path.basename(path)))
    except OSError as e:
        return ["não consegui copiar as notas para o vault: %s (nenhum slug foi religado)" % e]
    problems = []
    for slug_dir, state in states.items():
        slug = mb._basename(slug_dir)
        try:
            for f in link_slug(slug_dir, vault, state, plan.seen.get(slug, {})):
                problems.append("%s: %s foi escrito durante o --apply e difere do vault; a versão local está em %s"
                                % (slug, f, os.path.join(BACKUP_DIR, slug, "memory")))
        except OSError as e:
            problems.append("%s: %s (o slug ficou como estava)" % (slug, e))
    return problems


def handle_project(name, slug_dirs, apply):
    """'linked' | 'nothing' | 'refused' | 'error' for one project, printing what it does."""
    vault = os.path.join(mb.MEM_DIR, name)
    try:
        states = {s: slug_state(s, vault) for s in slug_dirs}
        plan = plan_project(name, vault, states)
    except OSError as e:
        print("ERRO %s: não consegui ler a memória (%s). Nada foi mexido neste projeto." % (name, e))
        return "error"
    additions, conflicts, blockers = plan.additions, plan.conflicts, plan.blockers
    if not os.path.isdir(vault) and not additions and not conflicts:
        broken = [s for s, st in states.items() if st == "dangling"]
        if not broken and not blockers:
            return "nothing"  # no memory anywhere yet: Claude has not written any for it
        blockers = blockers + ["%s: link quebrado -> %s (o projeto sumiu do vault: recrie a pasta ou apague o link)."
                     % (mb._basename(s), short(os.path.realpath(os.path.join(s, "memory")))) for s in broken]
    if conflicts or blockers:
        report_refusal(name, vault, slug_dirs, conflicts, blockers)
        return "refused"

    if not additions and all(st == "linked" for st in states.values()):
        print("ok: %s (%d slug(s) já ligado(s))" % (name, len(states)))
        return "nothing"
    print("== %s -> %s%s" % (name, short(vault), "" if os.path.isdir(vault) else "  [novo no vault]"))
    for path in additions.values():
        print("   copiar p/ o vault: %s" % os.path.basename(path))
    for f in plan.old:
        print("   já publicada antes, vale o vault (cópia local guardada): %s" % f)
    for slug_dir, state in states.items():
        print("   %s: %s" % (ACTIONS[state], mb._basename(slug_dir)))
    if not apply:
        return "linked"
    problems = apply_project(name, vault, states, plan)
    if problems:
        print("ERRO %s:" % name)
        for text in problems:
            print("   " + text)
        return "error"
    return "linked"


def main(argv):
    """0 ok, 1 something refused or failed (named above), 2 an unexpected error. Python's
    own exit code for an uncaught exception is 1, which brain_sync would read as a refusal."""
    try:
        return run(argv)
    except Exception as e:  # noqa: BLE001 - reported, with an exit code of its own
        print("ERRO: link_memory.py parou (%s: %s). Nada mais foi mexido." % (type(e).__name__, e))
        return 2


def mixed_dirs():
    """Why --apply must not run, or None. Exactly one of the two dirs being the real one is
    never intended: the real ~/.claude would be linked into a throwaway vault, or throwaway
    notes adopted into the real one. 2026-10-20: a review script ran a sync test outside
    tests/ (no conftest isolating CLAUDE_DIR) and the Mac's 21 slugs ended up linked into a
    pytest temp dir, deleted by pytest minutes later."""
    home = os.path.expanduser("~")
    real_claude = same_path(mb.CLAUDE_DIR, os.path.join(home, ".claude"))
    real_brain = same_path(mb.BRAIN_DIR, os.path.join(home, "obsidian-brain"))
    if real_claude == real_brain:
        return None
    return ("CLAUDE_DIR=%s e BRAIN_DIR=%s: só um deles é o real. Defina os dois (teste) ou nenhum."
            % (mb.CLAUDE_DIR, mb.BRAIN_DIR))


def run(argv):
    apply = "--apply" in argv[1:]
    if apply and mixed_dirs():
        print("ERRO: nada foi ligado. " + mixed_dirs())
        return 2
    if not os.path.isdir(mb.MEM_DIR):
        print("ERRO: vault não encontrado em %s" % mb.MEM_DIR)
        return 1
    groups, skipped = group_slugs()
    results = [handle_project(name, slug_dirs, apply) for name, slug_dirs in groups]
    for slug, why in skipped:
        print("pulado: %s (%s)" % (slug, why))

    linked = results.count("linked")
    bad = results.count("refused") + results.count("error")
    print("%s: %d projeto(s) %s, %d recusado(s)/com erro, %d slug(s) pulado(s)."
          % ("aplicado" if apply else "simulação", linked, "ligado(s)" if apply else "a ligar", bad, len(skipped)))
    if not apply and linked:
        print("Nada foi alterado. Feche as outras sessões do Claude e rode com --apply para aplicar.")
    if apply and os.path.isdir(BACKUP_DIR):
        print("Pastas substituídas guardadas em %s" % short(BACKUP_DIR))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
