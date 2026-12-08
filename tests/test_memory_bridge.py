"""memory_bridge.py v5: the slug map is local and each host writes only its own file.

The script is run as a subprocess (it reads CLAUDE_DIR/BRAIN_DIR/BRIDGE_HOST at import
time), with every machine simulated by its own CLAUDE_DIR and a shared BRAIN_DIR.

Run: uv run --with pytest pytest tests/
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BRIDGE = Path(os.environ.get("BRIDGE_SCRIPT") or Path(__file__).resolve().parents[1] / "scripts" / "memory_bridge.py")


def bridge_version():
    return int(re.search(r"^BRIDGE_VERSION = (\d+)", BRIDGE.read_text(encoding="utf-8"), re.M).group(1))


def run_bridge(cmd, claude_dir, brain_dir, host, *extra):
    (brain_dir / "claude-memory").mkdir(parents=True, exist_ok=True)  # the vault always exists in real use
    env = dict(os.environ, CLAUDE_DIR=str(claude_dir), BRAIN_DIR=str(brain_dir), BRIDGE_HOST=host)
    args = ([cmd, "--legacy"] if cmd == "import" else [cmd]) + list(extra)  # import is off since v7 (memory is a link)
    out = subprocess.run([sys.executable, str(BRIDGE), *args], env=env, capture_output=True, text=True, encoding="utf-8", check=True)
    return out.stdout


def make_project(root, claude_dir, name, slug, notes=("note.md",)):
    """A repo dir with a .brain-project marker and a Claude slug dir whose transcript names it."""
    repo = root / ("repo-" + name)
    (repo / ".git").mkdir(parents=True)
    (repo / ".brain-project").write_text(name + "\n", encoding="utf-8")
    slug_dir = claude_dir / "projects" / slug
    (slug_dir / "memory").mkdir(parents=True)
    for n in notes:
        (slug_dir / "memory" / n).write_text("memory of %s\n" % name, encoding="utf-8")
    (slug_dir / "s1.jsonl").write_text(json.dumps({"cwd": str(repo)}) + "\n", encoding="utf-8")
    return repo, slug_dir


def write_legacy(brain_dir, data):
    path = brain_dir / "claude-memory" / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def files_under(directory):
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def test_export_does_not_touch_the_legacy_manifest_while_a_v4_host_uses_it(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")
    legacy = write_legacy(brain, {"hosts": {"WINPC": {"bridge_version": 4}}, "projects": {}})
    before = legacy.read_bytes()

    run_bridge("export", claude, brain, "MAC")

    assert legacy.read_bytes() == before


def test_host_file_is_published_once_and_not_rewritten_when_unchanged(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")

    run_bridge("export", claude, brain, "MAC")
    host_file = brain / "claude-memory" / "_hosts" / "MAC.json"
    first = host_file.stat().st_mtime_ns
    run_bridge("export", claude, brain, "MAC")
    run_bridge("import", claude, brain, "MAC")

    assert json.loads(host_file.read_text(encoding="utf-8")) == {"host": "MAC", "bridge_version": bridge_version()}
    assert host_file.stat().st_mtime_ns == first


def test_two_hosts_never_write_the_same_bookkeeping_file(tmp_path):
    brain = tmp_path / "brain"
    claude_a, claude_b = tmp_path / "a", tmp_path / "b"
    make_project(tmp_path, claude_a, "proj-a", "-slug-a")
    make_project(tmp_path / "b-side", claude_b, "proj-b", "C--slug-b")

    run_bridge("export", claude_a, brain, "MAC")
    after_a = files_under(brain)
    run_bridge("export", claude_b, brain, "WINPC")
    run_bridge("import", claude_b, brain, "WINPC")
    after_b = files_under(brain)

    changed_by_b = {f for f in after_a if after_a[f] != after_b.get(f)}
    assert changed_by_b == set(), "host B rewrote a file host A had written: %s" % changed_by_b
    assert not (brain / "claude-memory" / "manifest.json").exists()
    assert (claude_a / "memory_bridge_state.json").exists()
    assert (claude_b / "memory_bridge_state.json").exists()


def test_local_slug_map_is_seeded_from_the_legacy_manifest(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    (claude / "projects" / "-recorded-slug").mkdir(parents=True)  # no transcript: only the manifest knows it
    (brain / "claude-memory" / "proj-x").mkdir(parents=True)
    (brain / "claude-memory" / "proj-x" / "n.md").write_text("from the other PC\n", encoding="utf-8")
    write_legacy(brain, {"hosts": {"MAC": {"bridge_version": 4}},
                         "projects": {"proj-x": {"slugs": {"MAC": "-recorded-slug"}, "paths": {}}}})

    run_bridge("import", claude, brain, "MAC")

    assert (claude / "projects" / "-recorded-slug" / "memory" / "n.md").read_text(encoding="utf-8") == "from the other PC\n"
    state = json.loads((claude / "memory_bridge_state.json").read_text(encoding="utf-8"))
    assert state["projects"]["proj-x"]["slug"] == "-recorded-slug"


def test_import_does_not_treat_the_hosts_dir_as_a_project(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")
    run_bridge("export", claude, brain, "MAC")

    out = run_bridge("import", claude, brain, "MAC")

    assert "_hosts" not in out
    assert not any(p.name == "_hosts" for p in (claude / "projects").iterdir())


def test_legacy_manifest_is_retired_only_when_every_listed_host_runs_v5(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")
    legacy = write_legacy(brain, {"hosts": {"MAC": {"bridge_version": 4}, "WINPC": {"bridge_version": 4}},
                                  "projects": {}})

    run_bridge("export", claude, brain, "MAC")
    assert legacy.exists(), "WINPC is still on v4 and reads the legacy manifest"

    hosts = brain / "claude-memory" / "_hosts"
    (hosts / "WINPC.json").write_text(json.dumps({"host": "WINPC", "bridge_version": 5}), encoding="utf-8")
    run_bridge("export", claude, brain, "MAC")
    assert not legacy.exists()


def test_import_warns_about_a_host_on_an_older_bridge(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")
    write_legacy(brain, {"hosts": {"WINPC": {"bridge_version": 4}}, "projects": {}})

    out = run_bridge("import", claude, brain, "MAC")

    assert "WARN host WINPC runs bridge v4" in out


def test_status_lists_hosts_from_both_sources(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")
    write_legacy(brain, {"hosts": {"WINPC": {"bridge_version": 4}}, "projects": {}})
    run_bridge("export", claude, brain, "MAC")

    out = run_bridge("status", claude, brain, "MAC")

    assert "seen host MAC: bridge_version=%d" % bridge_version() in out
    assert "seen host WINPC: bridge_version=4  <-- OLDER" in out


# ------------------------------------------------------------------ review findings (2026-09-25)

def test_a_mac_hostname_with_and_without_local_is_one_host(tmp_path):
    """macOS answers gethostname() with or without ".local": that used to make two hosts."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    (claude / "projects" / "-recorded-slug").mkdir(parents=True)
    (brain / "claude-memory" / "proj-x").mkdir(parents=True)
    (brain / "claude-memory" / "proj-x" / "n.md").write_text("x\n", encoding="utf-8")
    legacy = write_legacy(brain, {"hosts": {"MAC.LOCAL": {"bridge_version": 4}, "WINPC": {"bridge_version": 4}},
                                  "projects": {"proj-x": {"slugs": {"MAC.LOCAL": "-recorded-slug"}, "paths": {}}}})

    run_bridge("import", claude, brain, "MAC.local")
    run_bridge("import", claude, brain, "MAC")
    hosts = brain / "claude-memory" / "_hosts"

    assert sorted(p.name for p in hosts.iterdir()) == ["MAC.json"]
    assert (claude / "projects" / "-recorded-slug" / "memory" / "n.md").exists(), "legacy key MAC.LOCAL seeds MAC"
    (hosts / "WINPC.json").write_text(json.dumps({"host": "WINPC", "bridge_version": 5}), encoding="utf-8")
    run_bridge("import", claude, brain, "MAC")
    assert not legacy.exists(), "MAC.LOCAL in the legacy list is the same host as MAC"


def test_a_real_project_whose_name_starts_with_an_underscore_still_imports(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "_scratch", "-slug-scratch")
    run_bridge("export", claude, brain, "MAC")
    other = tmp_path / "b"
    make_project(tmp_path / "b-side", other, "_scratch", "-slug-scratch-b", notes=())

    run_bridge("import", other, brain, "WINPC")

    assert (other / "projects" / "-slug-scratch-b" / "memory" / "note.md").exists()


def test_a_bare_ip_hostname_is_not_truncated(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "proj-a", "-slug-a")

    run_bridge("export", claude, brain, "10.0.0.5")

    assert [p.name for p in (brain / "claude-memory" / "_hosts").iterdir()] == ["10.0.0.5.json"]


# ------------------------------------------------------------------ Windows slugs (2026-09-25)

def load_bridge_module(monkeypatch, tmp_path):
    import importlib.util
    monkeypatch.setenv("CLAUDE_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("BRAIN_DIR", str(tmp_path / "brain"))
    spec = importlib.util.spec_from_file_location("memory_bridge_under_test", BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("folder, slug", [
    ("Projeto_Base", "C--Users-user-Documents-Projeto-Base"),
    ("Projeto_Café", "C--Users-user-Documents-Projeto-Caf-"),  # the slug in the real manifest
])
def test_a_windows_slug_resolves_to_its_real_folder(monkeypatch, tmp_path, folder, slug):
    """Review finding: after the drive letter a "-" was left over and no Windows slug ever resolved."""
    import ntpath
    mod = load_bridge_module(monkeypatch, tmp_path)
    tree = {"C:\\": ["Users", "Windows"], "C:\\Users": ["user", "Public"],
            "C:\\Users\\user": ["Documents"], "C:\\Users\\user\\Documents": [folder, "outro"]}
    target = "C:\\Users\\user\\Documents\\" + folder
    monkeypatch.setattr(mod.os, "listdir", lambda p: tree[p] if p in tree else (_ for _ in ()).throw(OSError(p)))
    monkeypatch.setattr(mod.os.path, "join", ntpath.join)
    monkeypatch.setattr(mod.os.path, "isdir", lambda p: p in tree or p == target)

    assert mod.guess_cwd_from_slug(slug) == target


def _fake_tree(monkeypatch, mod, tree, target):
    import ntpath
    monkeypatch.setattr(mod.os, "listdir", lambda p: tree[p] if p in tree else (_ for _ in ()).throw(OSError(p)))
    monkeypatch.setattr(mod.os.path, "join", ntpath.join)
    monkeypatch.setattr(mod.os.path, "isdir", lambda p: p in tree or p == target)


def test_a_slug_on_another_drive_resolves_too(monkeypatch, tmp_path):
    """Audit 2026-09-26: only "C" was recognized as a drive; a project on D: resolved to None."""
    mod = load_bridge_module(monkeypatch, tmp_path)
    target = "D:\Work\MyProj"
    _fake_tree(monkeypatch, mod, {"D:\\": ["Work"], "D:\Work": ["MyProj"]}, target)

    assert mod.guess_cwd_from_slug("D--Work-MyProj") == target


def test_a_posix_slug_whose_first_folder_is_one_letter_is_not_a_drive(monkeypatch, tmp_path):
    """A Windows drive leaves TWO dashes ("C:\\" -> "C--"); "/c/x" leaves one ("-c-x")."""
    import ntpath
    mod = load_bridge_module(monkeypatch, tmp_path)
    root = mod.os.sep
    target = ntpath.join(ntpath.join(root, "c"), "x")
    _fake_tree(monkeypatch, mod, {root: ["c"], ntpath.join(root, "c"): ["x"]}, target)

    assert mod.guess_cwd_from_slug("-c-x") == target


# ------------------------------------------------------------------ export reverse-lookup by slug (2026-10-01)

MANGLED = {  # real project name -> the slug Claude Code derives on Windows (accent/_/space -> "-")
    "Projeto_Café": "C--Users-zz-Documents-Projeto-Caf-",
    "Café Único": "C--Users-zz-Documents-Caf---nico",
}


def make_orphan_slug(claude_dir, slug, note="note.md"):
    """A slug dir with memory but NO transcript and no folder on disk to rebuild a cwd from
    (Claude purges old transcripts; the repo may have moved). "zz" is not a real user."""
    mem = claude_dir / "projects" / slug / "memory"
    mem.mkdir(parents=True)
    (mem / note).write_text("memory of %s\n" % slug, encoding="utf-8")


def seed_local_state(claude_dir, names_to_slugs):
    state = {"version": 2, "projects": {n: {"slug": s} for n, s in names_to_slugs.items()}}
    (claude_dir / "memory_bridge_state.json").write_text(json.dumps(state), encoding="utf-8")


def vault_folders(brain_dir):
    return sorted(p.name for p in (brain_dir / "claude-memory").iterdir() if p.name != "_hosts")


def test_export_writes_mangled_slugs_into_the_canonical_folder(tmp_path):
    """The 2026-09-20 incident: an unrecoverable cwd made export fall back to the slug's tail
    ("Projeto-Caf") and recreate an alias folder next to the canonical "Projeto_Café"."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    for name, slug in MANGLED.items():
        make_orphan_slug(claude, slug)
        (brain / "claude-memory" / name).mkdir(parents=True)  # canonical folder already published
    seed_local_state(claude, MANGLED)

    run_bridge("export", claude, brain, "WINPC")

    assert vault_folders(brain) == sorted(MANGLED)
    for name in MANGLED:
        assert (brain / "claude-memory" / name / "note.md").exists()


def test_export_ignores_a_recorded_name_that_has_no_vault_folder(tmp_path):
    """State still holds the alias an old bridge recorded for this slug; only a name the
    vault publishes (the one import iterates) is trusted."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    slug = MANGLED["Projeto_Café"]
    make_orphan_slug(claude, slug)
    (brain / "claude-memory" / "Projeto_Café").mkdir(parents=True)
    seed_local_state(claude, {"Projeto-Caf": slug, "Projeto_Café": slug})

    run_bridge("export", claude, brain, "WINPC")

    assert vault_folders(brain) == ["Projeto_Café"]


def test_export_of_an_unknown_orphan_slug_keeps_the_old_fallback(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_orphan_slug(claude, "C--Users-zz-Documents-Novo-Projeto")

    run_bridge("export", claude, brain, "WINPC")

    assert vault_folders(brain) == ["Novo-Projeto"]


def test_a_transcript_cwd_still_wins_over_the_recorded_slug(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    make_project(tmp_path, claude, "from-marker", "C--Users-zz-Documents-Projeto-Caf-")
    (brain / "claude-memory" / "Projeto_Café").mkdir(parents=True)
    seed_local_state(claude, {"Projeto_Café": "C--Users-zz-Documents-Projeto-Caf-"})

    run_bridge("export", claude, brain, "WINPC")

    assert "from-marker" in vault_folders(brain)


def test_import_and_export_resolve_the_same_slug_both_ways(tmp_path):
    """Import goes vault name -> slug; export now goes slug -> vault name through the same map."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    slug = MANGLED["Projeto_Café"]
    (claude / "projects" / slug).mkdir(parents=True)
    (brain / "claude-memory" / "Projeto_Café").mkdir(parents=True)
    (brain / "claude-memory" / "Projeto_Café" / "n.md").write_text("from the other PC\n", encoding="utf-8")
    seed_local_state(claude, {"Projeto_Café": slug})

    run_bridge("import", claude, brain, "WINPC")
    (claude / "projects" / slug / "memory" / "n.md").write_text("edited here\n", encoding="utf-8")
    run_bridge("export", claude, brain, "WINPC")

    assert vault_folders(brain) == ["Projeto_Café"]
    assert (brain / "claude-memory" / "Projeto_Café" / "n.md").read_text(encoding="utf-8") == "edited here\n"


def _dir_link(target, link):
    if os.name == "nt":
        import _winapi
        # A junction needs an existing target, unlike a symlink: make it, link, then remove it,
        # which leaves the same broken link a deleted target leaves.
        dangling = not os.path.exists(target)
        if dangling:
            os.makedirs(target)
        _winapi.CreateJunction(str(target), str(link))
        if dangling:
            os.rmdir(target)
    else:
        os.symlink(target, link, target_is_directory=True)


def test_export_and_import_leave_a_slug_linked_into_the_vault_alone(tmp_path):
    """v6 (10-19): link_memory.py makes a slug's memory the vault folder itself. There is nothing
    to copy, and if the slug's name later resolves to ANOTHER project (a marker edited), a copy
    would pour one project's memory into the other's, in both directions."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    _, slug_dir = make_project(tmp_path, claude, "proj-b", "-slug-b")
    proj_a = brain / "claude-memory" / "proj-a"
    proj_a.mkdir(parents=True)
    (proj_a / "a.md").write_bytes(b"memory of proj-a\n")  # bytes: write_text writes CRLF on Windows
    proj_b = brain / "claude-memory" / "proj-b"
    proj_b.mkdir()
    (proj_b / "b.md").write_bytes(b"memory of proj-b\n")
    shutil.rmtree(slug_dir / "memory")
    _dir_link(proj_a, slug_dir / "memory")

    run_bridge("export", claude, brain, "MAC")
    run_bridge("import", claude, brain, "MAC")

    assert files_under(proj_a) == {"a.md": b"memory of proj-a\n"}
    assert files_under(proj_b) == {"b.md": b"memory of proj-b\n"}


def test_export_skips_a_loose_copy_of_a_project_already_linked_into_the_vault(tmp_path):
    """A slug opened after the migration (a new subfolder) starts as a real folder. Its export
    would win on mtime and overwrite the note the linked slug edits live."""
    claude, brain = tmp_path / "a", tmp_path / "brain"
    repo, linked_slug = make_project(tmp_path, claude, "proj", "-slug-linked", notes=())
    live = brain / "claude-memory" / "proj"
    live.mkdir(parents=True)
    (live / "MEMORY.md").write_text("live\n", encoding="utf-8")
    shutil.rmtree(linked_slug / "memory")
    _dir_link(live, linked_slug / "memory")
    (repo / "site").mkdir()
    loose = claude / "projects" / "-slug-loose"
    (loose / "memory").mkdir(parents=True)
    (loose / "memory" / "MEMORY.md").write_text("stale copy\n", encoding="utf-8")
    (loose / "s1.jsonl").write_text(json.dumps({"cwd": str(repo / "site")}) + "\n", encoding="utf-8")

    out = run_bridge("export", claude, brain, "MAC")

    assert (live / "MEMORY.md").read_text(encoding="utf-8") == "live\n"
    assert "WARN" in out and "-slug-loose" in out


def test_import_survives_a_broken_memory_link(tmp_path):
    claude, brain = tmp_path / "a", tmp_path / "brain"
    _, broken = make_project(tmp_path, claude, "proj-a", "-slug-a")
    shutil.rmtree(broken / "memory")
    _dir_link(tmp_path / "nowhere", broken / "memory")
    make_project(tmp_path, claude, "proj-b", "-slug-b", notes=())
    for name in ("proj-a", "proj-b"):
        (brain / "claude-memory" / name).mkdir(parents=True)
        (brain / "claude-memory" / name / "n.md").write_text(name + "\n", encoding="utf-8")

    out = run_bridge("import", claude, brain, "MAC")

    assert "import done" in out
    assert (claude / "projects" / "-slug-b" / "memory" / "n.md").read_text(encoding="utf-8") == "proj-b\n"


# ------------------------------------------------------------------ v7: memory is a link into the vault

def test_import_is_off_unless_the_legacy_copy_is_asked_for(tmp_path):
    """The first /resume on a PC that just received v7 still runs the old step 0.5 import
    (the skill text was loaded before setup-sync). It must not copy over a project the
    linker refused, whose local note may be an edit the vault never had."""
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    make_project(tmp_path, claude, "proj", "-slug-proj")
    (brain / "claude-memory" / "proj").mkdir(parents=True)
    (brain / "claude-memory" / "proj" / "note.md").write_text("vault\n", encoding="utf-8")
    local = claude / "projects" / "-slug-proj" / "memory" / "note.md"
    local.write_text("edited only here\n", encoding="utf-8")
    old = local.stat().st_mtime - 3600
    os.utime(local, (old, old))
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(brain), BRIDGE_HOST="WINPC")

    out = subprocess.run([sys.executable, str(BRIDGE), "import"], env=env, capture_output=True,
                         text=True, encoding="utf-8", check=True).stdout

    assert "import is off" in out
    assert local.read_text(encoding="utf-8") == "edited only here\n"


def test_export_only_copies_the_slugs_it_is_given(tmp_path):
    """brain_sync passes the slugs link_memory could not name; a project it refused stays put."""
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    make_project(tmp_path, claude, "kept", "-slug-kept")
    make_project(tmp_path, claude, "refused", "-slug-refused")
    (brain / "claude-memory").mkdir(parents=True)
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(brain), BRIDGE_HOST="MAC")

    subprocess.run([sys.executable, str(BRIDGE), "export", "--only", "-slug-kept"], env=env, check=True,
                   capture_output=True)

    assert (brain / "claude-memory" / "kept" / "note.md").exists()
    assert not (brain / "claude-memory" / "refused").exists()


def test_export_with_an_empty_only_list_copies_nothing(tmp_path):
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    make_project(tmp_path, claude, "proj", "-slug-proj")
    (brain / "claude-memory").mkdir(parents=True)
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(brain), BRIDGE_HOST="MAC")

    subprocess.run([sys.executable, str(BRIDGE), "export", "--only", ""], env=env, check=True, capture_output=True)

    assert not (brain / "claude-memory" / "proj").exists()


def test_export_never_copies_into_a_project_the_linker_refused(tmp_path):
    """A slug link_memory cannot name may still get, from the bridge's looser rules (an alias
    in memory_bridge_state.json, a transcript cwd), the name of a project it refused."""
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    make_project(tmp_path, claude, "refused", "-slug-dead-alias")
    (brain / "claude-memory").mkdir(parents=True)
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(brain), BRIDGE_HOST="MAC")

    out = subprocess.run([sys.executable, str(BRIDGE), "export", "--only", "-slug-dead-alias",
                          "--skip-project", "Refused"], env=env, check=True, capture_output=True,
                         text=True, encoding="utf-8").stdout

    assert not (brain / "claude-memory" / "refused").exists(), out
    assert "refused" in out.lower()


def test_export_warns_about_a_host_on_an_older_bridge(tmp_path):
    """Before v7 only the import said so, and nothing runs the import any more."""
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    hosts = brain / "claude-memory" / "_hosts"
    hosts.mkdir(parents=True)
    (hosts / "WINPC.json").write_text(json.dumps({"host": "WINPC", "bridge_version": 5}), encoding="utf-8")
    claude.mkdir()
    (claude / "projects").mkdir()

    out = run_bridge("export", claude, brain, "MAC")

    assert "WARN host WINPC runs bridge v5" in out and "/resume" in out, out


def write_host(brain, host, version):
    hosts = brain / "claude-memory" / "_hosts"
    hosts.mkdir(parents=True, exist_ok=True)
    (hosts / (host + ".json")).write_text(json.dumps({"host": host, "bridge_version": version}), encoding="utf-8")
    return hosts


def test_export_can_leave_the_host_warning_to_brain_sync(tmp_path):
    """v8 (10-26): brain_sync exports BEFORE its rebase, when the vault may still hold another
    PC's host file from weeks ago; it asks `hosts` after the rebase instead."""
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    write_host(brain, "WINPC", 5)
    (claude / "projects").mkdir(parents=True)

    out = run_bridge("export", claude, brain, "MAC", "--no-host-warn")

    assert "export done" in out, out
    assert "WARN host" not in out, out


def test_hosts_names_only_the_hosts_on_an_older_bridge_and_writes_nothing(tmp_path):
    claude, brain = tmp_path / "claude", tmp_path / "brain"
    hosts = write_host(brain, "WINPC", 5)
    write_host(brain, "LINUX", bridge_version())
    claude.mkdir()
    before = files_under(brain)

    out = run_bridge("hosts", claude, brain, "MAC")

    assert "WARN host WINPC runs bridge v5" in out, out
    assert "LINUX" not in out, out
    assert not (hosts / "MAC.json").exists()
    assert files_under(brain) == before
