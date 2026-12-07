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

Each machine remembers, per project, its own local slug so ``export`` can name a slug (and
the legacy ``import --legacy`` knows where to write) even before a transcript names the cwd. **That map is local**
(``~/.claude/memory_bridge_state.json``), never in the vault. Up to v4 it lived in a
shared ``claude-memory/manifest.json`` that BOTH machines rewrote on every run, stamping
``last_run``/``updated`` into almost every entry: six sync conflicts between 2026-08-05
and 2026-09-25 came from that one file. A host only ever reads its OWN entries, so
sharing it bought nothing. What other machines do need to see is which bridge version
each host runs (the Windows copy once lagged six weeks): each host publishes
``claude-memory/_hosts/<HOST>.json`` with no timestamps, rewritten only when it changes.
One writer per file means git has nothing to conflict on.

``export`` goes the other way (slug -> name) through that same local map: when a slug's cwd
cannot be rebuilt (transcripts purged, folder moved) it asks ``name_for_slug`` for the vault
name recorded for it, instead of falling back to the slug's mangled tail (``Projeto-Caf``),
which resurrected alias folders in the vault on 2026-09-20.

Legacy ``manifest.json`` is read once to seed the local map and never written again. A
v4 host still writing it is its sole writer (no conflict); once every host listed in it
publishes v5+, the file is deleted.

Since v7 (2026-10-20) a project's memory is normally a LINK into the vault (link_memory.py),
so there is nothing to copy for it: the normal flow is ``brain_sync.py sync``, which links
every slug and then runs ``export --only`` for the few slugs the linker cannot name.

Directions:
  export   local Claude memory  ->  obsidian-brain  (brain_sync passes --only: just the slugs
           link_memory.py could not name; --no-host-warn leaves the host check to ``hosts``)
  import   OFF since v7: a no-op unless --legacy (the old vault -> local copy)
  status   show the mapping and what each direction would do (read-only)
  hosts    name every other host on an older bridge (read-only). brain_sync runs it AFTER its
           rebase: the export runs before it, when the vault may still hold another PC's host
           file from weeks ago (2026-10-26: a false "runs bridge v5" for a Mac on v7)

Design rules (mirrors session_end_log.py): NEVER break the caller. On any error the
export/import paths print a warning and exit 0. Files are only ever added/overwritten,
never deleted — worst case a stale file lingers, there is no data loss.

Usage:
  python3 memory_bridge.py export [--only SLUG,...] [--skip-project NAME]... [--no-host-warn]
  python3 memory_bridge.py import --legacy
  python3 memory_bridge.py status
  python3 memory_bridge.py hosts

Env overrides (for testing): CLAUDE_DIR, BRAIN_DIR.
"""

import json
import os
import shutil
import socket
import sys
import unicodedata

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.environ.get("CLAUDE_DIR", os.path.join(HOME, ".claude"))
BRAIN_DIR = os.environ.get("BRAIN_DIR", os.path.join(HOME, "obsidian-brain"))
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")
MEM_DIR = os.path.join(BRAIN_DIR, "claude-memory")
LEGACY_MANIFEST_PATH = os.path.join(MEM_DIR, "manifest.json")  # v1-v4, shared: read-only now
HOSTS_DIR = os.path.join(MEM_DIR, "_hosts")                     # one file per host, one writer each
LOCAL_STATE_PATH = os.path.join(CLAUDE_DIR, "memory_bridge_state.json")  # this host only, never synced
def norm_host(name):
    """macOS answers gethostname() with or without ".local" depending on the network:
    unnormalized, one Mac shows up as two hosts, one of them forever "outdated"."""
    name = name or ""
    if name.replace(".", "").isdigit():  # a bare IP: every dot is significant
        return name
    return name.split(".")[0].upper()


HOST = norm_host(os.environ.get("BRIDGE_HOST") or socket.gethostname()) or "UNKNOWN-HOST"

# Bumped on every behaviour change; published per host in _hosts/ so `status` and `import`
# can show which machine is still running an old copy (the Windows one lagged for 6 weeks).
BRIDGE_VERSION = 8  # 1 basename · 2 mtime guard (09-02) · 3 .brain-project marker · 4 marker walks up to repo root + import feeds every clone (09-18) · 5 slug map local, _hosts/ per host (09-25) · 6 slugs linked into the vault are left alone (10-19) · 7 import off, export --only (10-20) · 8 host check after the pull: export --no-host-warn + hosts (10-26)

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


def stable_name(slug_dir, state=None):
    """Return the real project name for a projects/<slug> dir.

    Order: ``.brain-project`` marker in the repo (if the cwd exists on this machine)
    > basename(cwd) from the newest session transcript or the filesystem walk > the
    vault name this host recorded for the slug (``state``, see ``name_for_slug``) >
    de-slugified tail of the folder name. The tail is the last resort because it is
    the lossy one: it turns "Projeto_Café" into "Projeto-Caf" and, on export, creates
    an alias folder next to the canonical one.
    """
    cwd = cwd_for_slug(slug_dir) or guess_cwd_from_slug(_basename(slug_dir))
    if cwd:
        name = marker_name(cwd) or _basename(cwd)
        if name:
            return name
    name = name_for_slug(_basename(slug_dir), state)
    if name:
        return name
    # Fallback: strip a leading "...-Documents-"/"-Downloads-" prefix from the slug.
    slug = _basename(slug_dir).rstrip("-")
    for anchor in ("-Documents-", "-Downloads-"):
        idx = slug.rfind(anchor)
        if idx != -1:
            return slug[idx + len(anchor) :] or slug
    return slug


def _read_json(path):
    """Parsed JSON dict, None when the file is missing, or None + WARN when unreadable
    (typically git conflict markers): an unreadable file is reported, never trusted."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
        log("WARN %s is not a JSON object — ignored." % path)
    except (OSError, ValueError) as e:
        log("WARN could not read %s (%s) — merge conflict? Ignored." % (path, e))
    return None


def _write_json_if_changed(path, data):
    """Write only when the content differs. An unchanged rewrite still bumps the mtime
    and, for a file in the vault, leaves the git tree dirty for no reason — the dirt that
    fed the autostash conflicts."""
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return True


def load_state():
    """This host's {project name: {slug, path}} map. Seeded once from the legacy shared
    manifest (its slugs[HOST]/paths[HOST] entries) when the local file does not exist yet."""
    state = _read_json(LOCAL_STATE_PATH)
    if state is not None and isinstance(state.get("projects"), dict):
        return state
    state = {"version": 2, "projects": {}}
    legacy = _read_json(LEGACY_MANIFEST_PATH) or {}
    for name, proj in (legacy.get("projects") or {}).items():
        slug = _for_this_host(proj.get("slugs"))
        if slug:
            state["projects"][name] = {"slug": slug, "path": _for_this_host(proj.get("paths"))}
    return state


def _for_this_host(per_host):
    """The value a legacy {host: value} map holds for this host, matched on the normalized
    name (v4 keys look like "USERS-MACBOOK-AIR.LOCAL")."""
    for h, v in (per_host or {}).items():
        if norm_host(h) == HOST and v:
            return v
    return None


def save_state(state):
    _write_json_if_changed(LOCAL_STATE_PATH, state)


def _record(state, name, slug=None, path=None):
    proj = state["projects"].setdefault(name, {})
    if slug:
        proj["slug"] = slug
    if path:
        proj["path"] = path


def name_for_slug(slug, state):
    """The vault project name this host has recorded for `slug`, or None.

    The inverse of the map ``import`` walks (vault name -> recorded slug), read from the
    same ``state["projects"]``. Only a name that still has a folder in the vault counts:
    that is the canonical set ``import`` iterates, and it keeps an alias an old bridge
    recorded (``Projeto-Caf``) from being trusted. Several canonical names on one slug is
    odd but possible; the first in sorted order wins so the choice is stable.
    """
    if not state:
        return None
    names = sorted(n for n, proj in state.get("projects", {}).items()
                   if proj.get("slug") == slug and _is_project_dir(n))
    return names[0] if names else None


def _host_file(host):
    safe = "".join(c if c.isalnum() or c in "._-" else "-" for c in host)
    return os.path.join(HOSTS_DIR, safe + ".json")


def publish_host():
    """claude-memory/_hosts/<HOST>.json — only this host writes it, only when it changes."""
    if os.path.isdir(MEM_DIR):
        _write_json_if_changed(_host_file(HOST), {"host": HOST, "bridge_version": BRIDGE_VERSION})


def published_hosts():
    """{host: bridge_version} as published in _hosts/ (v5+ copies only)."""
    try:
        names = sorted(os.listdir(HOSTS_DIR))
    except OSError:
        names = []
    hosts = {}
    for f in names:
        data = _read_json(os.path.join(HOSTS_DIR, f)) if f.endswith(".json") else None
        if data and data.get("host"):
            hosts[norm_host(data["host"])] = data.get("bridge_version") or 0
    return hosts


def known_hosts():
    """published_hosts() plus hosts that only appear in the legacy manifest (a v4-or-older
    copy that never published a _hosts/ file)."""
    legacy = _read_json(LEGACY_MANIFEST_PATH) or {}
    hosts = {norm_host(h): (info or {}).get("bridge_version") or 0 for h, info in (legacy.get("hosts") or {}).items()}
    for h, v in published_hosts().items():
        hosts[h] = max(hosts.get(h, 0), v)
    return hosts


def outdated_hosts():
    return {h: v for h, v in known_hosts().items() if h != HOST and v < BRIDGE_VERSION}


def warn_outdated_hosts():
    for h, v in sorted(outdated_hosts().items()):
        log("WARN host %s runs bridge v%s (this one: v%d) — update it: run /resume on that PC "
            "(its setup-sync pulls claude-code-setup)." % (h, v, BRIDGE_VERSION))


def retire_legacy_manifest():
    """Delete the shared manifest once every host it lists publishes v5+ in _hosts/: from
    then on nobody writes it, and a stale copy would only mislead. While any host is still
    on v4 it stays, because that host still reads it. Deletion on both machines at once is
    not a git conflict (delete/delete)."""
    legacy = _read_json(LEGACY_MANIFEST_PATH)
    if legacy is None:
        return
    published = published_hosts()
    if all(published.get(norm_host(h), 0) >= 5 for h in (legacy.get("hosts") or {})):
        try:
            os.remove(LEGACY_MANIFEST_PATH)
            log("retired legacy %s: every host it lists now runs bridge v5+." % LEGACY_MANIFEST_PATH)
        except OSError as e:
            log("WARN could not remove legacy manifest: %s" % e)


# claude-memory/ holds one folder per project plus these bookkeeping names. An explicit
# list, not a "_" prefix rule: a real project called "_scratch" must still import.
RESERVED_MEM_ENTRIES = {"_hosts"}


def _is_project_dir(entry):
    return entry not in RESERVED_MEM_ENTRIES and os.path.isdir(os.path.join(MEM_DIR, entry))


def _key(name):
    """Project names as APFS/NTFS compare them: without case, one Unicode spelling."""
    return unicodedata.normalize("NFC", name).casefold()


def _linked_into_vault(mem):
    """True when a slug's memory IS a vault folder (link_memory.py, 2026-10-19).

    There is nothing to copy then, and copying would be harmful: if the slug's name later
    resolves to another project (a .brain-project edited), export would pour this folder
    into the other project's and import the other way round. A BROKEN link into the vault
    counts too (realpath still names its target): writing through it would fail."""
    real = os.path.normcase(os.path.realpath(mem))
    vault = os.path.normcase(os.path.realpath(MEM_DIR))
    return real == vault or real.startswith(vault + os.sep)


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
    def mtime(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0  # a dangling or vanished transcript: sorted last, and opening it fails below

    jsonls.sort(key=mtime, reverse=True)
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
    """Claude Code's rule: every character outside [a-zA-Z0-9] becomes "-". str.isalnum()
    would keep "é", so "Projeto_Café" never matched its slug "Projeto-Caf-"."""
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in name)


def guess_cwd_from_slug(slug):
    """Rebuild the real path from a Claude Code slug by matching the filesystem.

    The slug is lossy ("-" stands for "/", "_", " ", "." ...), so it is walked
    segment by segment against the directories that actually exist: at each level
    the entry whose own slug is a prefix of what is left wins. Returns None when the
    walk is ambiguous or dead-ends. Only used when no transcript carries a cwd.
    """
    # A Windows drive leaves TWO dashes, the colon and the backslash ("D:\Work" -> "D--Work");
    # a POSIX path leaves one ("/c/x" -> "-c-x"). Any drive letter, not only C.
    drive = len(slug) >= 3 and slug[0].isascii() and slug[0].isalpha() and slug[1:3] == "--"
    if drive:
        root, rest = slug[0].upper() + ":\\", slug[3:].strip("-")
    else:
        root, rest = os.sep, slug.strip("-")
    cur = root
    while rest:
        try:
            entries = os.listdir(cur)
        except OSError:
            return None
        matches = []
        for e in entries:
            es = _slugify(e)
            # rest lost its trailing "-" to the strip above: "Projeto_Café" -> "Projeto-Caf-"
            if rest == es or rest == es.rstrip("-") or rest.startswith(es + "-"):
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


def local_slugs_for_name(name, state=None):
    """Every local projects/<slug> whose real project name matches `name`.

    More than one is normal: the same repo cloned twice, or a session opened in a
    subfolder, each get their own slug — and Claude reads memory per slug, so an
    import that fed only the first one would leave the others stale."""
    target = name.strip().lower()
    return [_basename(d) for d in iter_slug_dirs()
            if slug_is_live(d) and stable_name(d, state).strip().lower() == target]


def local_slug_for_name(name, state=None):
    slugs = local_slugs_for_name(name, state)
    return slugs[0] if slugs else None


def do_export(only=None, skip_projects=(), host_warn=True):
    """only: the slugs to copy (brain_sync passes those link_memory.py cannot name: every
    other one it linked, or refused, and a refused project must stay exactly as it is).
    None copies every slug not linked into the vault, as before v7. skip_projects: the
    projects link_memory refused, never written even by a slug the looser stable_name
    (an alias in the state file, a transcript cwd) happens to give their name.
    host_warn=False: the caller checks the hosts itself once the vault is pulled (``hosts``)."""
    if not os.path.isdir(BRAIN_DIR):
        log("WARN obsidian-brain not found at %s — nothing exported." % BRAIN_DIR)
        return
    if host_warn:
        warn_outdated_hosts()
    if not os.path.isdir(PROJECTS_DIR):
        log("WARN no %s — nothing to export." % PROJECTS_DIR)
        return
    state = load_state()
    total_files = 0
    total_projects = 0
    total_protected = 0
    linked = 0
    owned = 0
    refused = {_key(n) for n in skip_projects}
    # Projects some slug here already reads and writes in the vault. Another slug of the
    # same project that is still a real folder (opened after the migration) is a loose
    # copy: exported, it would win on mtime over the note the linked slug edits live.
    linked_projects = {_key(_basename(os.path.realpath(os.path.join(d, "memory"))))
                       for d in iter_slug_dirs() if _linked_into_vault(os.path.join(d, "memory"))}
    for slug_dir in iter_slug_dirs():
        mem = os.path.join(slug_dir, "memory")
        if _linked_into_vault(mem):
            linked += 1
            continue
        files = _md_files(mem)
        if not files:
            continue
        if only is not None and _basename(slug_dir) not in only:
            owned += 1
            continue
        cwd = cwd_for_slug(slug_dir)
        if cwd and not os.path.isdir(cwd):
            # Folder renamed/moved: the marker can't be read and basename(cwd) is the OLD
            # name. Exporting would resurrect a stale brain folder. Say so, skip.
            log("WARN skipping %s: its cwd no longer exists (%s) — project folder renamed? "
                "Open it from its new path once so a fresh slug records the new cwd." % (_basename(slug_dir), cwd))
            continue
        name = stable_name(slug_dir, state)
        if _key(name) in refused:
            log("export left %s alone: it would write into %s, which link_memory.py refused." % (_basename(slug_dir), name))
            continue
        if _key(name) in linked_projects:
            log("WARN not exported: %s is a loose copy of %s, whose memory is already linked into the vault. "
                "Run link_memory.py to link it too." % (_basename(slug_dir), name))
            continue
        dst = os.path.join(MEM_DIR, name)
        n, protected = _copy_new(mem, dst, files)
        _report_protected("export", name, protected)
        total_protected += len(protected)
        _record(state, name, slug=_basename(slug_dir), path=cwd_for_slug(slug_dir))
        total_files += n
        total_projects += 1
        log("export %s <- %s (%d file%s)" % (name, _basename(slug_dir), n, "" if n == 1 else "s"))
    save_state(state)
    publish_host()
    retire_legacy_manifest()
    log("export done: %d file(s) across %d project(s) into %s" % (total_files, total_projects, MEM_DIR))
    if linked:
        log("export left %d slug(s) alone: their memory is linked into the vault (link_memory.py)." % linked)
    if owned:
        log("export left %d slug(s) to link_memory.py, which names their project (refused until merged by hand)." % owned)
    if total_protected:
        log("export kept %d newer file(s) on the brain side untouched (see PROTECTED above)." % total_protected)


def do_import():
    if not os.path.isdir(MEM_DIR):
        log("WARN %s not found — nothing to import (run export on the other PC first)." % MEM_DIR)
        return
    state = load_state()
    total_files = 0
    total_projects = 0
    total_protected = 0
    linked = 0
    skipped = []
    for entry in sorted(os.listdir(MEM_DIR)):
        if not _is_project_dir(entry):
            continue  # manifest.json, _hosts/
        src = os.path.join(MEM_DIR, entry)
        name = entry
        files = _md_files(src)
        if not files:
            continue
        slugs = local_slugs_for_name(name, state)
        recorded = state["projects"].get(name, {}).get("slug")
        if recorded and recorded not in slugs and os.path.isdir(os.path.join(PROJECTS_DIR, recorded)):
            slugs.append(recorded)  # manifest knows a slug this scan did not resolve (no transcript yet)
        if not slugs:
            skipped.append(name)
            continue
        for slug in slugs:
            dst = os.path.join(PROJECTS_DIR, slug, "memory")
            if _linked_into_vault(dst):
                linked += 1
                continue
            try:
                n, protected = _copy_new(src, dst, files)
            except OSError as e:  # e.g. memory is a broken link: one slug must not stop the import
                log("WARN could not import %s into %s: %s" % (name, slug, e))
                continue
            _report_protected("import", name, protected)
            total_protected += len(protected)
            total_files += n
            log("import %s -> %s (%d file%s)" % (name, slug, n, "" if n == 1 else "s"))
        _record(state, name, slug=slugs[0])
        total_projects += 1
    save_state(state)
    publish_host()
    retire_legacy_manifest()
    log("import done: %d file(s) across %d project(s)" % (total_files, total_projects))
    if linked:
        log("import left %d slug(s) alone: their memory is linked into the vault (link_memory.py)." % linked)
    warn_outdated_hosts()
    if total_protected:
        log("import kept %d newer local file(s) untouched (see PROTECTED above)." % total_protected)
    if skipped:
        log(
            "SKIPPED (no local slug yet — open each once in Claude Code on this machine, "
            "then re-run import): " + ", ".join(skipped)
        )


def do_status():
    log("host=%s bridge_version=%d" % (HOST, BRIDGE_VERSION))
    for h, v in sorted(known_hosts().items()):
        flag = "  <-- OLDER than this copy: run /resume on that PC (its setup-sync pulls claude-code-setup)" if v < BRIDGE_VERSION else ""
        log("  seen host %s: bridge_version=%s%s" % (h, v, flag))
    log("local slug map: %s (%s)" % (LOCAL_STATE_PATH, "ok" if os.path.exists(LOCAL_STATE_PATH) else "not yet written"))
    log("claude projects dir: %s (%s)" % (PROJECTS_DIR, "ok" if os.path.isdir(PROJECTS_DIR) else "MISSING"))
    log("obsidian memory dir: %s (%s)" % (MEM_DIR, "ok" if os.path.isdir(MEM_DIR) else "MISSING"))
    print()
    print("LOCAL projects with memory (export candidates):")
    state = load_state()
    if os.path.isdir(PROJECTS_DIR):
        for slug_dir in iter_slug_dirs():
            files = _md_files(os.path.join(slug_dir, "memory"))
            if files:
                cwd = cwd_for_slug(slug_dir) or guess_cwd_from_slug(_basename(slug_dir))
                via = " [%s]" % MARKER_FILE if marker_name(cwd) else ""
                dead = "  DEAD: cwd gone" if not slug_is_live(slug_dir) else ""
                print("  - %-28s <- %s (%d md)%s%s" % (stable_name(slug_dir, state), _basename(slug_dir), len(files), via, dead))
    print()
    print("OBSIDIAN memory (import candidates):")
    if os.path.isdir(MEM_DIR):
        for entry in sorted(os.listdir(MEM_DIR)):
            if not _is_project_dir(entry):
                continue
            files = _md_files(os.path.join(MEM_DIR, entry))
            slug = (
                state["projects"].get(entry, {}).get("slug")
                or local_slug_for_name(entry, state)
                or "?? (not opened here yet)"
            )
            print("  - %-28s -> %s (%d md)" % (entry, slug, len(files)))


def main(argv):
    global FORCE
    args = [a for a in argv[1:] if a not in ("--force", "--legacy", "--no-host-warn")]
    FORCE = "--force" in argv[1:]
    host_warn = "--no-host-warn" not in argv[1:]
    only = None
    if "--only" in args:
        i = args.index("--only")
        only = set(filter(None, args[i + 1].split(","))) if i + 1 < len(args) else set()
        args = args[:i] + args[i + 2:]
    skip_projects = []
    while "--skip-project" in args:
        i = args.index("--skip-project")
        skip_projects += args[i + 1:i + 2]
        args = args[:i] + args[i + 2:]
    if FORCE:
        log("WARNING --force: the mtime guard is OFF; an older source CAN overwrite newer files.")
    cmd = args[0] if args else "status"
    if cmd == "export":
        do_export(only, skip_projects, host_warn)
    elif cmd == "import":
        if "--legacy" not in argv[1:]:
            # The first /resume after v7 still runs the old step 0.5 import (its skill text was
            # read before setup-sync updated it): it must not copy over a project the linker
            # refused, whose local note may be an edit the vault never had.
            log("import is off since v7: Claude's memory is a link into the vault (link_memory.py), so the "
                "vault IS the memory and nothing is copied back. 'import --legacy' runs the old copy.")
            return 0
        do_import()
    elif cmd in ("status", "--status", "-s"):
        do_status()
    elif cmd == "hosts":
        warn_outdated_hosts()
    else:
        log("unknown command %r — use: export [--only SLUG,...] [--skip-project NAME]... [--no-host-warn] | "
            "import --legacy | status [--force] | hosts" % cmd)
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
