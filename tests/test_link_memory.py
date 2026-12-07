"""link_memory.py: every ~/.claude/projects/<slug>/memory becomes a LINK into the vault.

2026-10-19: eight sync failures in ten weeks came from the same memory travelling through
two git channels (a project repo and the vault) joined by an mtime-arbitrated copy. With a
link there is one physical copy, and the vault's git is the only channel between PCs.

The script is run as a subprocess (memory_bridge reads CLAUDE_DIR/BRAIN_DIR at import time).

Run: uv run --with pytest pytest tests/
"""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINKER = ROOT / "scripts" / "link_memory.py"
sys.path.insert(0, str(ROOT / "scripts"))
from link_sync_stack import is_link  # noqa: E402  (junction-aware on Python < 3.12 too)


def slugify(path):
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in str(path))


def make_repo(root, name, marker=True):
    repo = root / "work" / name
    (repo / ".git").mkdir(parents=True)
    if marker:
        (repo / ".brain-project").write_text((name if marker is True else marker) + "\n", encoding="utf-8")
    return repo


def write_notes(directory, notes):
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in notes.items():
        (directory / name).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return directory


def make_slug(claude, cwd, notes=None, slug=None):
    """A Claude slug dir whose transcript names cwd. notes={file: text} gives it a real memory dir."""
    slug_dir = claude / "projects" / (slug or slugify(cwd))
    slug_dir.mkdir(parents=True)
    (slug_dir / "s1.jsonl").write_text(json.dumps({"cwd": str(cwd)}) + "\n", encoding="utf-8")
    if notes is not None:
        write_notes(slug_dir / "memory", notes)
    return slug_dir


def vault(brain, name, notes=None):
    return write_notes(brain / "claude-memory" / name, notes or {})


def make_dir_link(target, link):
    if os.name == "nt":
        import _winapi
        # A junction needs an existing target, unlike a symlink: make it, link, then remove it,
        # which leaves the same broken link a vault folder deleted under a live slug leaves.
        dangling = not os.path.exists(target)
        if dangling:
            os.makedirs(target)
        _winapi.CreateJunction(str(target), str(link))
        if dangling:
            os.rmdir(target)
    else:
        os.symlink(target, link, target_is_directory=True)


def run_link(claude, brain, *args):
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(brain), BRIDGE_HOST="MAC")
    return subprocess.run([sys.executable, str(LINKER), *args], env=env, capture_output=True,
                          text=True, encoding="utf-8")


def points_to(link, target):
    return is_link(link) and os.path.samefile(link, target)


def files_in(directory):
    return {p.name: p.read_bytes() for p in Path(directory).iterdir() if p.is_file()}


def backups_of(claude, slug_dir):
    return list((claude / "backups").glob("memory-link-*/" + slug_dir.name + "/memory"))


def setup_dirs(tmp_path):
    return tmp_path / ".claude", tmp_path / "brain"


def test_without_apply_nothing_changes(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain)

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug / "memory")
    assert files_in(slug / "memory") == {"a.md": b"x\n"}
    assert "--apply" in out.stdout


def test_a_real_folder_equal_to_the_vault_is_backed_up_and_linked(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    v = vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    backups = backups_of(claude, slug)
    assert len(backups) == 1 and files_in(backups[0]) == {"a.md": b"x\n"}


def test_files_only_on_the_local_side_are_copied_into_the_vault(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n", "new.md": "local only\n"})
    v = vault(brain, "proj", {"a.md": "x\n", "other.md": "from the other pc\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert files_in(v) == {"a.md": b"x\n", "new.md": b"local only\n", "other.md": b"from the other pc\n"}
    assert points_to(slug / "memory", v)


def test_the_same_file_with_different_content_refuses_the_whole_project(tmp_path):
    """Two slugs of one project: one agrees with the vault, the other does not. Nothing moves."""
    claude, brain = setup_dirs(tmp_path)
    repo = make_repo(tmp_path, "proj")
    (repo / "site").mkdir()
    root_slug = make_slug(claude, repo, {"a.md": "x\n"})
    sub_slug = make_slug(claude, repo / "site", {"MEMORY.md": "mac\n"})
    v = vault(brain, "proj", {"a.md": "x\n", "MEMORY.md": "windows\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "RECUSADO" in out.stdout and "MEMORY.md" in out.stdout
    assert not is_link(root_slug / "memory") and not is_link(sub_slug / "memory")
    assert files_in(sub_slug / "memory") == {"MEMORY.md": b"mac\n"}
    assert files_in(v) == {"a.md": b"x\n", "MEMORY.md": b"windows\n"}
    assert not (claude / "backups").exists()


def test_line_endings_alone_are_not_a_conflict(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": b"x\r\ny\r\n"})
    v = vault(brain, "proj", {"a.md": b"x\ny\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(v) == {"a.md": b"x\ny\n"}


def test_a_link_into_a_repo_is_relinked_and_the_repo_folder_left_intact(tmp_path):
    """The old setup-memory.sh linked memory into the project repo: unlink, never delete."""
    claude, brain = setup_dirs(tmp_path)
    repo = make_repo(tmp_path, "proj")
    repo_memory = write_notes(repo / "notes-main" / "memory", {"a.md": "x\n"})
    slug = make_slug(claude, repo)
    make_dir_link(repo_memory, slug / "memory")
    v = vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(repo_memory) == {"a.md": b"x\n"}


def test_a_slug_without_memory_is_linked_when_the_vault_has_the_project(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"))
    v = vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)


def test_a_project_missing_from_the_vault_is_adopted(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    (brain / "claude-memory").mkdir(parents=True)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    v = brain / "claude-memory" / "proj"
    assert files_in(v) == {"a.md": b"x\n"}
    assert points_to(slug / "memory", v)


def test_running_again_finds_everything_already_linked(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    vault(brain, "proj", {"a.md": "x\n"})
    run_link(claude, brain, "--apply")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert "já ligado" in out.stdout
    assert len(backups_of(claude, slug)) == 1


def test_every_slug_of_a_project_ends_up_on_the_same_vault_folder(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    repo = make_repo(tmp_path, "proj")
    (repo / "site").mkdir()
    root_slug = make_slug(claude, repo, {"a.md": "x\n"})
    sub_slug = make_slug(claude, repo / "site", {"a.md": "x\n"})
    v = vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(root_slug / "memory", v) and points_to(sub_slug / "memory", v)


def test_writing_through_the_link_lands_in_the_vault(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    v = vault(brain, "proj", {"a.md": "x\n"})
    run_link(claude, brain, "--apply")

    (slug / "memory" / "b.md").write_text("written by Claude\n", encoding="utf-8")

    assert (v / "b.md").read_text(encoding="utf-8") == "written by Claude\n"


def test_a_slug_whose_project_folder_is_gone_is_left_alone(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, tmp_path / "work" / "gone", {"a.md": "x\n"})
    vault(brain, "gone", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug / "memory") and files_in(slug / "memory") == {"a.md": b"x\n"}


def test_a_slug_whose_name_only_the_slug_tail_gives_is_left_alone(tmp_path):
    """The lossy tail ("Projeto_Café" -> "Projeto-Caf") would create an alias folder in the vault."""
    claude, brain = setup_dirs(tmp_path)
    (brain / "claude-memory").mkdir(parents=True)
    slug = claude / "projects" / "-nowhere-at-all-xyz"
    write_notes(slug / "memory", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug / "memory")
    assert list((brain / "claude-memory").iterdir()) == []



def load_linker(monkeypatch, claude, brain):
    """In-process link_memory (to inject failures): memory_bridge reads its dirs at import."""
    monkeypatch.setenv("CLAUDE_DIR", str(claude))
    monkeypatch.setenv("BRAIN_DIR", str(brain))
    import link_memory
    import link_sync_stack
    import memory_bridge
    for mod in (memory_bridge, link_sync_stack, link_memory):
        importlib.reload(mod)
    return link_memory


def test_a_slug_linked_to_another_project_is_refused_and_its_files_stay_out(tmp_path):
    """A .brain-project renamed after linking: the old folder's notes are NOT this project's."""
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj", marker="proj-b"))
    proj_a = vault(brain, "proj-a", {"a.md": "memory of a\n"})
    proj_b = vault(brain, "proj-b", {"b.md": "memory of b\n"})
    make_dir_link(proj_a, slug / "memory")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "RECUSADO" in out.stdout and "proj-a" in out.stdout
    assert points_to(slug / "memory", proj_a)
    assert files_in(proj_b) == {"b.md": b"memory of b\n"}


def test_a_name_known_only_from_an_alias_the_bridge_recorded_is_left_alone(tmp_path):
    """Dead worktrees resolved through a vault folder the slug tail once created."""
    claude, brain = setup_dirs(tmp_path)
    alias = vault(brain, "repo--claude-worktrees-old", {"a.md": "x\n"})
    slug = claude / "projects" / "-gone-repo--claude-worktrees-old"
    write_notes(slug / "memory", {"a.md": "x\n"})
    (claude / "memory_bridge_state.json").write_text(json.dumps(
        {"version": 2, "projects": {alias.name: {"slug": slug.name}}}), encoding="utf-8")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug / "memory")


def test_subfolders_with_a_generic_name_in_two_repos_are_not_merged(tmp_path):
    """No marker and not a repo root: basename "docs" would make two repos share one folder."""
    claude, brain = setup_dirs(tmp_path)
    (brain / "claude-memory").mkdir(parents=True)
    a, b = make_repo(tmp_path, "a", marker=False), make_repo(tmp_path, "b", marker=False)
    (a / "docs").mkdir()
    (b / "docs").mkdir()
    slug_a = make_slug(claude, a / "docs", {"MEMORY.md": "repo a\n"})
    slug_b = make_slug(claude, b / "docs", {"note.md": "repo b\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug_a / "memory") and not is_link(slug_b / "memory")
    assert list((brain / "claude-memory").iterdir()) == []


def test_a_transcript_naming_another_folder_is_not_trusted(tmp_path):
    """The slug is the folder Claude opened; a transcript cwd that does not slugify back to it
    (a cd during the session) must not pick the project."""
    claude, brain = setup_dirs(tmp_path)
    x, y = make_repo(tmp_path, "x"), make_repo(tmp_path, "y")
    slug = make_slug(claude, y, {"a.md": "x\n"}, slug=slugify(x))
    vx = vault(brain, "x", {"a.md": "x\n"})
    vault(brain, "y", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", vx)


def test_a_vault_folder_spelled_with_other_case_is_reused(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    v = vault(brain, "Proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert [p.name for p in (brain / "claude-memory").iterdir()] == ["Proj"]


def test_file_names_differing_only_in_case_are_a_conflict(tmp_path):
    """On APFS/NTFS "Notes.md" and "notes.md" are one file: copying would overwrite it."""
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"Notes.md": "local\n"})
    v = vault(brain, "proj", {"notes.md": "vault\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert not is_link(slug / "memory")
    assert files_in(v) == {"notes.md": b"vault\n"}


def test_files_that_are_not_notes_block_the_project(tmp_path):
    """They would end up only in the backup, out of Claude's sight."""
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n", "data.json": "{}"})
    vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "data.json" in out.stdout
    assert not is_link(slug / "memory")


def test_a_name_the_vault_reserves_is_left_alone(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj", marker="_hosts"), {"a.md": "x\n"})
    vault(brain, "_hosts")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not is_link(slug / "memory")


def test_a_broken_link_is_relinked_to_the_vault(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"))
    make_dir_link(brain / "claude-memory" / "gone", slug / "memory")
    v = vault(brain, "proj", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)


def test_a_broken_link_whose_project_left_the_vault_is_reported(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    (brain / "claude-memory").mkdir(parents=True)
    slug = make_slug(claude, make_repo(tmp_path, "proj"))
    make_dir_link(brain / "claude-memory" / "proj", slug / "memory")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "link quebrado" in out.stdout


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX permissions enforced")
def test_an_unreadable_note_fails_only_its_own_project(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    slugs = {}
    for name in ("aaa", "bbb", "ccc"):
        slugs[name] = make_slug(claude, make_repo(tmp_path, name), {"a.md": "x\n"})
        vault(brain, name, {"a.md": "x\n"})
    locked = slugs["bbb"] / "memory" / "a.md"
    locked.chmod(0)
    try:
        out = run_link(claude, brain, "--apply")
    finally:
        locked.chmod(0o644)

    assert out.returncode == 1, out.stdout + out.stderr
    assert is_link(slugs["aaa"] / "memory") and is_link(slugs["ccc"] / "memory")
    assert not is_link(slugs["bbb"] / "memory")
    assert "aplicado:" in out.stdout


def test_a_link_that_cannot_be_created_puts_the_folder_back(tmp_path, monkeypatch):
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    vault(brain, "proj", {"a.md": "x\n"})
    lm = load_linker(monkeypatch, claude, brain)

    def refuse(src, dst):
        raise OSError("simulated: link refused")
    monkeypatch.setattr(lm, "make_link", refuse)

    assert lm.main(["link_memory.py", "--apply"]) == 1
    assert not is_link(slug / "memory")
    assert files_in(slug / "memory") == {"a.md": b"x\n"}


def test_a_note_written_during_apply_reaches_the_vault(tmp_path, monkeypatch):
    """A Claude session still open writes between the plan and the move."""
    claude, brain = setup_dirs(tmp_path)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    v = vault(brain, "proj", {"a.md": "x\n"})
    lm = load_linker(monkeypatch, claude, brain)
    real_rename = os.rename

    def rename_after_a_late_write(src, dst):
        if str(src) == str(slug / "memory"):
            (slug / "memory" / "late.md").write_bytes(b"written during apply\n")
        return real_rename(src, dst)
    monkeypatch.setattr(os, "rename", rename_after_a_late_write)

    assert lm.main(["link_memory.py", "--apply"]) == 0
    assert files_in(v) == {"a.md": b"x\n", "late.md": b"written during apply\n"}


# ------------------------------------------------------------------ versions the vault's git already has

def commit_vault(brain, message="sync"):
    """Commit the vault as it is now, as brain_sync does on every sync."""
    def git(*args):
        subprocess.run(["git", "-C", str(brain), *args], check=True, capture_output=True)
    if not (brain / ".git").exists():
        git("init", "-q", "-b", "main")
        git("config", "user.name", "T")
        git("config", "user.email", "t@example.com")
        (brain / ".gitattributes").write_text("* text=auto eol=lf\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", message)
    return git


def test_a_local_version_the_vault_history_already_has_is_stale_not_a_conflict(tmp_path):
    """A PC that pulled the vault but never imported it keeps the version before the pull:
    it holds nothing unpublished, so the vault's current version wins."""
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"MEMORY.md": "v1\n"})
    commit_vault(brain)
    (v / "MEMORY.md").write_bytes(b"v2\n")  # bytes: write_text would write CRLF on Windows
    commit_vault(brain)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"MEMORY.md": "v1\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(v) == {"MEMORY.md": b"v2\n"}
    assert files_in(backups_of(claude, slug)[0]) == {"MEMORY.md": b"v1\n"}
    assert "MEMORY.md" in out.stdout


def test_a_local_version_never_published_still_refuses(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"MEMORY.md": "v1\n"})
    commit_vault(brain)
    (v / "MEMORY.md").write_text("v2\n", encoding="utf-8")
    commit_vault(brain)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"MEMORY.md": "edited only on this PC\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert "RECUSADO" in out.stdout and "MEMORY.md" in out.stdout
    assert not is_link(slug / "memory")


def test_a_note_deleted_from_the_vault_is_not_brought_back(tmp_path):
    """Copying every local-only note resurrected deletions for weeks (2026-09-09, 10-08)."""
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"a.md": "x\n", "old.md": "obsolete\n"})
    commit_vault(brain)
    (v / "old.md").unlink()
    commit_vault(brain, "delete old.md")
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n", "old.md": "obsolete\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(v) == {"a.md": b"x\n"}
    assert "old.md" in out.stdout
    assert files_in(backups_of(claude, slug)[0]) == {"a.md": b"x\n", "old.md": b"obsolete\n"}


def test_a_version_published_only_on_the_remote_counts_as_known(tmp_path):
    """Windows pulled the project repo (memory files rewritten, fresh mtime) before the
    vault: origin/main already has that version, even though main does not yet."""
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"MEMORY.md": "v1\n"})
    git = commit_vault(brain)
    (v / "MEMORY.md").write_text("v2\n", encoding="utf-8")
    commit_vault(brain)
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("reset", "-q", "--hard", "HEAD~1")
    repo = make_repo(tmp_path, "proj")
    repo_memory = write_notes(repo / "notes-main" / "memory", {"MEMORY.md": "v2\n"})
    slug = make_slug(claude, repo)
    make_dir_link(repo_memory, slug / "memory")

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(v) == {"MEMORY.md": b"v1\n"}, "the pull that follows brings v2"
    assert files_in(repo_memory) == {"MEMORY.md": b"v2\n"}


def test_a_crlf_copy_of_a_published_version_is_known(tmp_path):
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"MEMORY.md": "v1\nline\n"})
    commit_vault(brain)
    (v / "MEMORY.md").write_text("v2\n", encoding="utf-8")
    commit_vault(brain)
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"MEMORY.md": b"v1\r\nline\r\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)


def test_a_vault_without_git_still_refuses_any_difference(tmp_path):
    """No history to consult: every difference is a conflict, as before."""
    claude, brain = setup_dirs(tmp_path)
    vault(brain, "proj", {"MEMORY.md": "v2\n"})
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"MEMORY.md": "v1\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1, out.stdout + out.stderr
    assert not is_link(slug / "memory")


def test_a_note_deleted_on_a_merged_side_branch_is_known(tmp_path):
    """Default history simplification hides a side branch whose merge is TREESAME to main
    (a note added and deleted there): Obsidian Git or a manual pull can make such merges."""
    claude, brain = setup_dirs(tmp_path)
    v = vault(brain, "proj", {"a.md": "x\n"})
    git = commit_vault(brain)
    git("checkout", "-q", "-b", "side")
    (v / "n.md").write_text("short-lived\n", encoding="utf-8")
    commit_vault(brain, "add n.md")
    (v / "n.md").unlink()
    commit_vault(brain, "delete n.md")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge side", "side")
    git("branch", "-q", "-D", "side")
    slug = make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "x\n", "n.md": "short-lived\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(slug / "memory", v)
    assert files_in(v) == {"a.md": b"x\n"}


def test_a_refusal_names_a_diff_command_that_works_in_every_shell(tmp_path):
    """PowerShell's diff is Compare-Object, which compares the two path STRINGS."""
    claude, brain = setup_dirs(tmp_path)
    make_slug(claude, make_repo(tmp_path, "proj"), {"a.md": "local\n"})
    vault(brain, "proj", {"a.md": "vault\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 1 and "git diff --no-index" in out.stdout, out.stdout


def test_an_unexpected_error_is_reported_with_its_own_exit_code(tmp_path, monkeypatch, capsys):
    """Python exits 1 on an uncaught exception, which brain_sync reads as "a project was refused"."""
    claude, brain = setup_dirs(tmp_path)
    vault(brain, "proj", {"a.md": "x\n"})
    lm = load_linker(monkeypatch, claude, brain)

    def broken():
        raise ValueError("simulated")
    monkeypatch.setattr(lm, "group_slugs", broken)

    assert lm.main(["link_memory.py", "--apply"]) == 2
    assert "ERRO" in capsys.readouterr().out


def test_the_real_claude_dir_is_never_linked_into_another_vault(tmp_path):
    """2026-10-20: a review script ran a sync test outside tests/ (no conftest), with BRAIN_DIR
    set and CLAUDE_DIR not. The real ~/.claude got its 21 slugs linked into a pytest temp
    vault, which pytest deleted minutes later. Here the "real" home is a temp HOME."""
    home = tmp_path / "home"
    slug = make_slug(home / ".claude", make_repo(tmp_path, "proj"), {"a.md": "x\n"})
    other_vault = tmp_path / "throwaway-brain"
    vault(other_vault, "proj", {"a.md": "x\n"})
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_DIR"}
    env.update(HOME=str(home), USERPROFILE=str(home), BRAIN_DIR=str(other_vault))

    out = subprocess.run([sys.executable, str(LINKER), "--apply"], env=env, capture_output=True,
                         text=True, encoding="utf-8")

    assert out.returncode == 2, out.stdout + out.stderr
    assert "CLAUDE_DIR" in out.stdout and "BRAIN_DIR" in out.stdout
    assert not is_link(slug / "memory")


def test_an_unreadable_transcript_does_not_stop_the_other_projects(tmp_path):
    """A transcript listdir sees but stat cannot (a dangling symlink, a file deleted meanwhile)."""
    claude, brain = setup_dirs(tmp_path)
    a = make_slug(claude, make_repo(tmp_path, "aaa"), {"a.md": "x\n"})
    b = make_slug(claude, make_repo(tmp_path, "bbb"), {"a.md": "x\n"})
    try:
        os.symlink(tmp_path / "gone.jsonl", a / "zz-dangling.jsonl")
    except OSError as e:  # Windows without Developer Mode: WinError 1314, no file symlinks
        pytest.skip("this OS does not let the test create a file symlink: %s" % e)
    va, vb = vault(brain, "aaa", {"a.md": "x\n"}), vault(brain, "bbb", {"a.md": "x\n"})

    out = run_link(claude, brain, "--apply")

    assert out.returncode == 0, out.stdout + out.stderr
    assert points_to(a / "memory", va) and points_to(b / "memory", vb)


def test_a_slug_that_fails_to_resolve_is_skipped_alone(tmp_path, monkeypatch, capsys):
    claude, brain = setup_dirs(tmp_path)
    a = make_slug(claude, make_repo(tmp_path, "aaa"), {"a.md": "x\n"})
    b = make_slug(claude, make_repo(tmp_path, "bbb"), {"a.md": "x\n"})
    vault(brain, "aaa", {"a.md": "x\n"})
    vb = vault(brain, "bbb", {"a.md": "x\n"})
    lm = load_linker(monkeypatch, claude, brain)
    real_resolve = lm.resolve

    def resolve(slug_dir):
        if os.path.basename(slug_dir) == a.name:
            raise TypeError("simulated: a transcript with \"cwd\": 5")
        return real_resolve(slug_dir)
    monkeypatch.setattr(lm, "resolve", resolve)

    assert lm.main(["link_memory.py", "--apply"]) == 0
    assert points_to(b / "memory", vb) and not is_link(a / "memory")
    assert "pulado: %s (erro" % a.name in capsys.readouterr().out
