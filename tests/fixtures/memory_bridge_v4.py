#!/usr/bin/env python3
"""memory_bridge.py — sync Claude Code per-project memory across machines via obsidian-brain.

Claude Code stores project memory at ``~/.claude/projects/<slug>/memory/*.md`` where
``<slug>`` is the project's absolute path with every ``[^a-zA-Z0-9]`` turned into ``-``.
That slug DIFFERS across machines (``C--Users-user-Documents-Projeto-Caf-`` on Windows
vs ``-Users-user-Documents-Projeto-Caf-`` on macOS), so the memory can't be synced by
copying the raw folder.

This bridge mirrors those files into ``~/obsidian-brain/claude-memory/<ProjectName>/`` —
addressed by the *real* project name (``Projeto_Café``), which is identical on every
machine — so the files ride the obsidian-brain git sync, and restores them into the
correct local ``<slug>`` on each machine.

The stable ``<ProjectName>`` is ``basename(cwd)`` read from the project's own session
transcripts (``projects/<slug>/*.jsonl`` carry a ``"cwd"`` field with the real path),
which preserves accents/underscores that the slug mangles.

**Override: a ``.brain-project`` file in the repo root wins over basename(cwd).** The
same repo cloned as ``Documents\\Alpha`` on one PC and ``Documents/alpha-notes``
on the other produced TWO brain folders that drifted apart for six weeks without a
single warning (2026-08-05 -> 2026-09-18). A one-line marker committed to the repo
travels with git, so every machine agrees on the name whatever the local folder is
called. Contents: the project name on the first non-empty line; ``#`` comments allowed.

A manifest (``claude-memory/manifest.json``) records, per project, the slug on each host
so ``import`` knows where to write even before this machine has ever opened the project.

Directions:
  export   local Claude memory  ->  obsidian-brain   (run before /end-session's git push)
  import   obsidian-brain        ->  local Claude memory (run after /resume's git pull)
  status   show the mapping and what each direction would do (read-only)

Design rules (mirrors session_end_log.py): NEVER break the caller. On any error the
export/import paths print a warning and exit 0. Files are only ever added/overwritten,
never deleted — worst case a stale file lingers, there is no data loss.

Usage:
  python3 memory_bridge.py export
  python3 memory_bridge.py import
  python3 memory_bridge.py status

Env overrides (for testing): CLAUDE_DIR, BRAIN_DIR.
"""

import json
import os
import shutil
import socket
import sys
from datetime import datetime

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.environ.get("CLAUDE_DIR", os.path.join(HOME, ".claude"))
BRAIN_DIR = os.environ.get("BRAIN_DIR", os.path.join(HOME, "obsidian-brain"))
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")
MEM_DIR = os.path.join(BRAIN_DIR, "claude-memory")
MANIFEST_PATH = os.path.join(MEM_DIR, "manifest.json")
HOST = socket.gethostname().upper() or "UNKNOWN-HOST"

# Bumped on every behaviour change; recorded per host in the manifest so `status` can
# show which machine is still running an old copy (the Windows one lagged for 6 weeks).
BRIDGE_VERSION = 4  # 1 basename · 2 mtime guard (09-02) · 3 .brain-project marker · 4 marker walks up to repo root + import feeds every clone (09-18)

# Optional per-repo override of the project name (see module docstring).
MARKER_FILE = ".brain-project"

# Force UTF-8 on our own streams so logging accented project names (Projeto_Café)
# never raises or mojibakes when stdout is a pipe or a legacy-codepage console.
for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if _reconf is not None:
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def log(msg):
    print("[memory-bridge] " + msg)


def _basename(path):
    """OS-independent basename that handles both \\ and / separators."""
    norm = str(path).replace("\\", "/").rstrip("/")
    return os.path.basename(norm)


_MARKER_CACHE = {}


def marker_name(cwd):
    """Project name declared by ``<cwd>/.brain-project``, or None.

    Returns None when the file is missing, unreadable, empty, or names something that
    is not a plain folder name (path separators, ``..``): a bad marker must degrade to
    the basename rule, never to a broken brain path. Memoized per cwd so the WARN for
    a bad marker is printed once, not once per lookup.
    """
    if not cwd:
        return None
    if cwd not in _MARKER_CACHE:
        _MARKER_CACHE[cwd] = _read_marker(cwd)
    return _MARKER_CACHE[cwd]


def _marker_path(cwd):
    """<dir>/.brain-project for cwd or the nearest ancestor, stopping at the repo root
    (a dir containing .git) or the filesystem root. A session opened in a subfolder of
    the repo (site/, scripts/, notes-main/) must resolve to the same project."""
    d = os.path.abspath(cwd)
    while True:
        cand = os.path.join(d, MARKER_FILE)
        if os.path.isfile(cand):
            return cand
        if os.path.exists(os.path.join(d, ".git")):
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _read_marker(cwd):
    path = _marker_path(cwd)
    if not path:
        return None
    try:
        # utf-8-sig: a BOM written by a Windows editor would otherwise survive .strip()
        # and silently create a second brain folder ("\ufeffAlpha" != "Alpha").
        with open(path, encoding="utf-8-sig") as fh:
            for line in fh:
                name = line.split("#", 1)[0].strip()
                if name:
                    break
            else:
                return None
    except (OSError, UnicodeDecodeError):
        return None
    if name in (".", "..") or "/" in name or "\\" in name or len(name) > 100:
        log("WARN ignoring invalid %s in %s: %r" % (MARKER_FILE, cwd, name))
        return None
    return name


def stable_name(slug_dir):
    """Return the real project name for a projects/<slug> dir.

    Order: ``.brain-project`` marker in the repo (if the cwd exists on this machine)
    > basename(cwd) from the newest session transcript > de-slugified tail of the
    folder name when no transcript with a cwd is found.
    """
    cwd = cwd_for_slug(slug_dir) or guess_cwd_from_slug(_basename(slug_dir))
    if cwd:
        name = marker_name(cwd) or _basename(cwd)
        if name:
            return name
    # Fallback: strip a leading "...-Documents-"/"-Downloads-" prefix from the slug.
    slug = _basename(slug_dir).rstrip("-")
    for anchor in ("-Documents-", "-Downloads-"):
        idx = slug.rfind(anchor)
        if idx != -1:
            return slug[idx + len(anchor) :] or slug
    return slug


def load_manifest():
    """Manifest dict, or a fresh one. A manifest that EXISTS but cannot be parsed
    (typically git merge-conflict markers) is reported loudly: silently starting
    from an empty one would drop every other host's slug records on the next save."""
    if not os.path.exists(MANIFEST_PATH):
        return {"version": 1, "projects": {}}
    try:
        with open(MANIFEST_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("projects"), dict):
            return data
        log("WARN %s has an unexpected shape — starting from an empty manifest." % MANIFEST_PATH)
    except (OSError, ValueError) as e:
        log("WARN could not read %s (%s) — merge conflict? Starting from an EMPTY manifest; "
            "other hosts' slug records will be rewritten." % (MANIFEST_PATH, e))
    return {"version": 1, "projects": {}}


def save_manifest(manifest):
    os.makedirs(MEM_DIR, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")


def _record(manifest, name, slug=None, path=None):
    hosts = manifest.setdefault("hosts", {})
    hosts[HOST] = {"bridge_version": BRIDGE_VERSION, "last_run": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")}
    proj = manifest["projects"].setdefault(name, {})
    slugs = proj.setdefault("slugs", {})
    paths = proj.setdefault("paths", {})
    if slug:
        slugs[HOST] = slug
    if path:
        paths[HOST] = path
    proj["updated"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _md_files(directory):
    try:
        return [f for f in os.listdir(directory) if f.endswith(".md") and os.path.isfile(os.path.join(directory, f))]
    except OSError:
        return []


# Filesystem mtime granularity, not a real edit. Two files written in the same
# second are treated as the same age, never as one being newer.
MTIME_TOLERANCE_S = 1

# Set by main() from the --force flag: bypasses the guard in _copy_new.
FORCE = False


def _copy_new(src_dir, dst_dir, files):
    """Copy files src->dst, never letting an OLDER source clobber a NEWER destination.

    Why the guard exists: this function is used symmetrically by export and
    import. On 2026-09-01 an import copied a brain snapshot dated 2026-07-24 over
    memory committed that same morning, deleting 160 lines across 11 files. It
    was the third time that bug landed. shutil.copy2 preserves the source mtime,
    which is exactly what makes the two sides comparable: if the destination is
    newer than the source, the source is stale and copying it is a regression,
    not a sync.

    Returns (n_copied, protected). `protected` names the files left untouched --
    callers MUST report it, because a silent skip is the same failure mode as
    the silent overwrite it replaces.

    Known limit: mtime is a proxy for "last real edit". git clone/reset/checkout
    rewrite mtimes to "now" without changing content, so right after one of those
    the guard can point the wrong way for files that DO differ. Identical files are
    skipped by content first, which removes the common false positive; for the rest,
    read the PROTECTED list and decide, or re-run with --force.
    """
    os.makedirs(dst_dir, exist_ok=True)
    n = 0
    protected = []
    for f in files:
        s = os.path.join(src_dir, f)
        d = os.path.join(dst_dir, f)
        try:
            if os.path.exists(d):
                # Same bytes: nothing to sync. Checked BEFORE the mtime guard because git
                # checkout/clone/reset rewrite mtimes without touching content, and the
                # guard would otherwise report a bogus PROTECTED for identical files.
                if _same_content(s, d):
                    continue
                if not FORCE and os.path.getmtime(d) > os.path.getmtime(s) + MTIME_TOLERANCE_S:
                    protected.append(f)
                    continue
            shutil.copy2(s, d)
            n += 1
        except OSError as e:
            log("WARN could not copy %s: %s" % (f, e))
    return n, protected


def _same_content(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def _report_protected(direction, name, protected):
    """Say out loud which files were refused, and how to override deliberately."""
    if not protected:
        return
    log(
        "PROTECTED %s %s: %d file(s) NOT overwritten because the destination is "
        "NEWER than the source: %s" % (direction, name, len(protected), ", ".join(sorted(protected)))
    )
    log("          The source is stale. Sync the other direction first, or re-run with --force.")


def cwd_for_slug(slug_dir):
    """Real cwd string (native path) from the newest transcript, or None."""
    try:
        jsonls = [os.path.join(slug_dir, f) for f in os.listdir(slug_dir) if f.endswith(".jsonl")]
    except OSError:
        return None
    jsonls.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for jf in jsonls:
        try:
            with open(jf, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if i > 400:
                        break
                    if '"cwd"' in line:
                        try:
                            cwd = json.loads(line).get("cwd")
                        except ValueError:
                            cwd = None
                        if cwd:
                            return cwd
        except OSError:
            continue
    return None


def _slugify(name):
    return "".join(c if c.isalnum() else "-" for c in name)


def guess_cwd_from_slug(slug):
    """Rebuild the real path from a Claude Code slug by matching the filesystem.

    The slug is lossy ("-" stands for "/", "_", " ", "." ...), so it is walked
    segment by segment against the directories that actually exist: at each level
    the entry whose own slug is a prefix of what is left wins. Returns None when the
    walk is ambiguous or dead-ends. Only used when no transcript carries a cwd.
    """
    rest = slug.strip("-")
    root = "C:\\" if rest[:1].upper() == "C" and rest[1:2] == "-" else os.sep
    if root != os.sep:
        rest = rest[2:]
    cur = root
    while rest:
        try:
            entries = os.listdir(cur)
        except OSError:
            return None
        matches = []
        for e in entries:
            es = _slugify(e)
            if rest == es or rest.startswith(es + "-"):
                matches.append(e)
        if not matches:
            return None
        e = max(matches, key=len)  # longest match: "notes-app-ai" over "notes-app"
        cur = os.path.join(cur, e)
        rest = rest[len(_slugify(e)):].lstrip("-")
    return cur if os.path.isdir(cur) else None


def slug_is_live(slug_dir):
    """False when the slug's cwd is known and no longer exists (renamed folder, removed worktree)."""
    cwd = cwd_for_slug(slug_dir)
    return not cwd or os.path.isdir(cwd)


def iter_slug_dirs():
    try:
        for entry in sorted(os.listdir(PROJECTS_DIR)):
            p = os.path.join(PROJECTS_DIR, entry)
            if os.path.isdir(p):
                yield p
    except OSError:
        return


def local_slugs_for_name(name):
    """Every local projects/<slug> whose real project name matches `name`.

    More than one is normal: the same repo cloned twice, or a session opened in a
    subfolder, each get their own slug — and Claude reads memory per slug, so an
    import that fed only the first one would leave the others stale."""
    target = name.strip().lower()
    return [_basename(d) for d in iter_slug_dirs()
            if slug_is_live(d) and stable_name(d).strip().lower() == target]


def local_slug_for_name(name):
    slugs = local_slugs_for_name(name)
    return slugs[0] if slugs else None


def do_export():
    if not os.path.isdir(BRAIN_DIR):
        log("WARN obsidian-brain not found at %s — nothing exported." % BRAIN_DIR)
        return
    if not os.path.isdir(PROJECTS_DIR):
        log("WARN no %s — nothing to export." % PROJECTS_DIR)
        return
    manifest = load_manifest()
    total_files = 0
    total_projects = 0
    total_protected = 0
    for slug_dir in iter_slug_dirs():
        mem = os.path.join(slug_dir, "memory")
        files = _md_files(mem)
        if not files:
            continue
        cwd = cwd_for_slug(slug_dir)
        if cwd and not os.path.isdir(cwd):
            # Folder renamed/moved: the marker can't be read and basename(cwd) is the OLD
            # name. Exporting would resurrect a stale brain folder. Say so, skip.
            log("WARN skipping %s: its cwd no longer exists (%s) — project folder renamed? "
                "Open it from its new path once so a fresh slug records the new cwd." % (_basename(slug_dir), cwd))
            continue
        name = stable_name(slug_dir)
        dst = os.path.join(MEM_DIR, name)
        n, protected = _copy_new(mem, dst, files)
        _report_protected("export", name, protected)
        total_protected += len(protected)
        _record(manifest, name, slug=_basename(slug_dir), path=cwd_for_slug(slug_dir))
        total_files += n
        total_projects += 1
        log("export %s <- %s (%d file%s)" % (name, _basename(slug_dir), n, "" if n == 1 else "s"))
    save_manifest(manifest)
    log("export done: %d file(s) across %d project(s) into %s" % (total_files, total_projects, MEM_DIR))
    if total_protected:
        log("export kept %d newer file(s) on the brain side untouched (see PROTECTED above)." % total_protected)


def do_import():
    if not os.path.isdir(MEM_DIR):
        log("WARN %s not found — nothing to import (run export on the other PC first)." % MEM_DIR)
        return
    manifest = load_manifest()
    total_files = 0
    total_projects = 0
    total_protected = 0
    skipped = []
    for entry in sorted(os.listdir(MEM_DIR)):
        src = os.path.join(MEM_DIR, entry)
        if not os.path.isdir(src):
            continue  # skips manifest.json
        name = entry
        files = _md_files(src)
        if not files:
            continue
        slugs = local_slugs_for_name(name)
        recorded = manifest["projects"].get(name, {}).get("slugs", {}).get(HOST)
        if recorded and recorded not in slugs and os.path.isdir(os.path.join(PROJECTS_DIR, recorded)):
            slugs.append(recorded)  # manifest knows a slug this scan did not resolve (no transcript yet)
        if not slugs:
            skipped.append(name)
            continue
        for slug in slugs:
            dst = os.path.join(PROJECTS_DIR, slug, "memory")
            n, protected = _copy_new(src, dst, files)
            _report_protected("import", name, protected)
            total_protected += len(protected)
            total_files += n
            log("import %s -> %s (%d file%s)" % (name, slug, n, "" if n == 1 else "s"))
        _record(manifest, name, slug=slugs[0])
        total_projects += 1
    save_manifest(manifest)
    log("import done: %d file(s) across %d project(s)" % (total_files, total_projects))
    if total_protected:
        log("import kept %d newer local file(s) untouched (see PROTECTED above)." % total_protected)
    if skipped:
        log(
            "SKIPPED (no local slug yet — open each once in Claude Code on this machine, "
            "then re-run import): " + ", ".join(skipped)
        )


def do_status():
    log("host=%s bridge_version=%d" % (HOST, BRIDGE_VERSION))
    for h, info in sorted(load_manifest().get("hosts", {}).items()):
        v = info.get("bridge_version")
        flag = "  <-- OLDER than this copy: update it (git pull claude-code-setup + copy scripts/)" if (v or 0) < BRIDGE_VERSION else ""
        log("  seen host %s: bridge_version=%s last_run=%s%s" % (h, v, info.get("last_run"), flag))
    log("claude projects dir: %s (%s)" % (PROJECTS_DIR, "ok" if os.path.isdir(PROJECTS_DIR) else "MISSING"))
    log("obsidian memory dir: %s (%s)" % (MEM_DIR, "ok" if os.path.isdir(MEM_DIR) else "MISSING"))
    print()
    print("LOCAL projects with memory (export candidates):")
    if os.path.isdir(PROJECTS_DIR):
        for slug_dir in iter_slug_dirs():
            files = _md_files(os.path.join(slug_dir, "memory"))
            if files:
                cwd = cwd_for_slug(slug_dir) or guess_cwd_from_slug(_basename(slug_dir))
                via = " [%s]" % MARKER_FILE if marker_name(cwd) else ""
                dead = "  DEAD: cwd gone" if not slug_is_live(slug_dir) else ""
                print("  - %-28s <- %s (%d md)%s%s" % (stable_name(slug_dir), _basename(slug_dir), len(files), via, dead))
    print()
    print("OBSIDIAN memory (import candidates):")
    manifest = load_manifest()
    if os.path.isdir(MEM_DIR):
        for entry in sorted(os.listdir(MEM_DIR)):
            src = os.path.join(MEM_DIR, entry)
            if not os.path.isdir(src):
                continue
            files = _md_files(src)
            slug = (
                manifest["projects"].get(entry, {}).get("slugs", {}).get(HOST)
                or local_slug_for_name(entry)
                or "?? (not opened here yet)"
            )
            print("  - %-28s -> %s (%d md)" % (entry, slug, len(files)))


def main(argv):
    global FORCE
    args = [a for a in argv[1:] if a != "--force"]
    FORCE = "--force" in argv[1:]
    if FORCE:
        log("WARNING --force: the mtime guard is OFF; an older source CAN overwrite newer files.")
    cmd = args[0] if args else "status"
    if cmd == "export":
        do_export()
    elif cmd == "import":
        do_import()
    elif cmd in ("status", "--status", "-s"):
        do_status()
    else:
        log("unknown command %r — use: export | import | status [--force]" % cmd)
        return 2
    return 0


if __name__ == "__main__":
    # export/import must never break the caller (/resume, /end-session): swallow and exit 0.
    try:
        rc = main(sys.argv)
    except Exception as e:  # noqa: BLE001 - deliberate catch-all
        log("ERROR (ignored): %s" % e)
        rc = 0
    sys.exit(rc if rc else 0)
