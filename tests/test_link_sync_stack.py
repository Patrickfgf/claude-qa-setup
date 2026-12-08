"""link_sync_stack.py: ~/.claude/scripts and the sync skills are links into this repo.

2026-09-26: a fix made straight in ~/.claude/skills/end-session on Windows never reached
the repo, and the Mac's next version would have undone it. With links there is one copy:
editing what is installed IS editing the repo, and `git status` shows it.

Run: uv run --with pytest pytest tests/
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINKER = ROOT / "scripts" / "link_sync_stack.py"
LINKED = ("scripts", "skills/resume", "skills/end-session")


def make_setup(tmp_path):
    setup = tmp_path / "claude-code-setup"
    (setup / "scripts").mkdir(parents=True)
    (setup / "scripts" / "brain_sync.py").write_text("repo\n", encoding="utf-8")
    for skill in ("resume", "end-session"):
        (setup / "skills" / skill).mkdir(parents=True)
        (setup / "skills" / skill / "SKILL.md").write_text(skill + " do repo\n", encoding="utf-8")
    claude = tmp_path / ".claude"
    (claude / "skills" / "outro-skill").mkdir(parents=True)
    return setup, claude


def link(setup, claude, *args, managed=None):
    managed = managed or claude.parent / "no-managed-skills"
    env = dict(
        os.environ,
        CLAUDE_DIR=str(claude),
        BRAIN_SETUP_DIR=str(setup),
        CLAUDE_MANAGED_SKILLS_DIR=str(managed),
    )
    return subprocess.run(
        [sys.executable, str(LINKER), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def dir_link(src, dst):
    """A directory link the way the linker makes one (junction on Windows, symlink elsewhere)."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(src), str(dst))
    else:
        os.symlink(src, dst, target_is_directory=True)


def skill(folder, name):
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: %s\ndescription: x\n---\n\nbody\n" % name, encoding="utf-8"
    )
    return folder


def is_link(p):
    return os.path.islink(p) or getattr(os.path, "isjunction", lambda _: False)(p)


def points_to(dst, src):
    return is_link(dst) and os.path.samefile(dst, src)


def test_missing_entries_become_links_into_the_repo(tmp_path):
    setup, claude = make_setup(tmp_path)

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout + out.stderr
    for rel in LINKED:
        assert points_to(claude / rel, setup / rel), rel
    assert (claude / "skills" / "outro-skill").is_dir()


def test_editing_the_installed_file_edits_the_repo(tmp_path):
    setup, claude = make_setup(tmp_path)
    link(setup, claude)

    (claude / "skills" / "end-session" / "SKILL.md").write_text("fix local\n", encoding="utf-8")

    assert (setup / "skills" / "end-session" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == "fix local\n"


def test_running_twice_changes_nothing(tmp_path):
    setup, claude = make_setup(tmp_path)
    link(setup, claude)

    out = link(setup, claude)

    assert out.returncode == 0 and out.stdout.count("já ligado") == len(LINKED), out.stdout


def test_a_copy_identical_to_the_repo_is_backed_up_outside_skills_and_linked(tmp_path):
    """A backup left inside skills/ would load as a second 'resume' skill."""
    setup, claude = make_setup(tmp_path)
    (claude / "skills" / "resume").mkdir()
    (claude / "skills" / "resume" / "SKILL.md").write_bytes(
        b"resume do repo\r\n"
    )  # CRLF: same content

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")
    assert sorted(p.name for p in (claude / "skills").iterdir()) == [
        "end-session",
        "outro-skill",
        "resume",
    ]
    assert list((claude / "backups").rglob("SKILL.md"))


def test_a_copy_that_differs_from_the_repo_is_refused_and_left_alone(tmp_path):
    setup, claude = make_setup(tmp_path)
    (claude / "scripts" / "__pycache__").mkdir(parents=True)
    (claude / "scripts" / "__pycache__" / "x.pyc").write_bytes(b"\0")  # never counts
    (claude / "scripts" / "brain_sync.py").write_text("editado só aqui\n", encoding="utf-8")
    (claude / "scripts" / "so_aqui.py").write_text("x\n", encoding="utf-8")

    out = link(setup, claude)

    assert out.returncode == 1
    assert (
        "brain_sync.py" in out.stdout and "so_aqui.py" in out.stdout and "x.pyc" not in out.stdout
    )
    assert not is_link(claude / "scripts")
    assert (claude / "scripts" / "brain_sync.py").read_text(encoding="utf-8") == "editado só aqui\n"


def test_force_moves_a_differing_copy_to_the_backup_and_links(tmp_path):
    setup, claude = make_setup(tmp_path)
    (claude / "scripts").mkdir()
    (claude / "scripts" / "so_aqui.py").write_text("x\n", encoding="utf-8")

    out = link(setup, claude, "--force")

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "scripts", setup / "scripts")
    [saved] = list((claude / "backups").rglob("so_aqui.py"))
    assert saved.read_text(encoding="utf-8") == "x\n"


def test_a_link_into_another_checkout_of_this_stack_is_repointed(tmp_path):
    """The clone moved: its old link takes nothing from anyone."""
    setup, claude = make_setup(tmp_path)
    old = tmp_path / "old-checkout" / "scripts"
    old.mkdir(parents=True)
    (old / "link_sync_stack.py").write_text("# the stack\n", encoding="utf-8")
    link(old.parent, claude)  # scripts -> old checkout (skills missing there: skipped)

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "scripts", setup / "scripts")
    assert old.is_dir()  # only the link was replaced, never the old target


def test_a_broken_link_is_replaced(tmp_path):
    setup, claude = make_setup(tmp_path)
    gone = tmp_path / "gone"
    gone.mkdir()
    (claude / "skills" / "resume").parent.mkdir(parents=True, exist_ok=True)
    dir_link(gone, claude / "skills" / "resume")
    gone.rmdir()

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")


def test_a_link_to_a_folder_outside_this_stack_is_refused_and_left_alone(tmp_path):
    """The work account may put its own resume there: not ours to replace."""
    setup, claude = make_setup(tmp_path)
    theirs = skill(tmp_path / "company-tools" / "resume", "resume")
    dir_link(theirs, claude / "skills" / "resume")

    out = link(setup, claude)

    assert out.returncode == 1
    assert "RECUSADO" in out.stdout and "resume" in out.stdout
    assert points_to(claude / "skills" / "resume", theirs)
    assert points_to(claude / "skills" / "end-session", setup / "skills" / "end-session")


def test_force_removes_only_a_foreign_link_never_its_target(tmp_path):
    setup, claude = make_setup(tmp_path)
    theirs = skill(tmp_path / "company-tools" / "resume", "resume")
    dir_link(theirs, claude / "skills" / "resume")

    out = link(setup, claude, "--force")

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")
    assert (theirs / "SKILL.md").is_file()


def test_a_skill_the_account_syncs_keeps_its_name(tmp_path):
    setup, claude = make_setup(tmp_path)
    synced = skill(claude / "skills" / "synced" / "bucket-1" / "resume", "resume")
    before = (synced / "SKILL.md").read_bytes()

    out = link(setup, claude)

    assert out.returncode == 1
    assert "já tem uma skill 'resume'" in out.stdout
    assert not (claude / "skills" / "resume").exists()
    assert (synced / "SKILL.md").read_bytes() == before
    assert points_to(claude / "skills" / "end-session", setup / "skills" / "end-session")
    assert points_to(claude / "scripts", setup / "scripts")


def test_a_skill_the_organization_installs_is_matched_by_its_frontmatter_name(tmp_path):
    setup, claude = make_setup(tmp_path)
    managed = tmp_path / "etc-claude-code-skills"
    skill(managed / "fim-de-sessao", "end-session")

    out = link(setup, claude, managed=managed)

    assert out.returncode == 1
    assert "já tem uma skill 'end-session'" in out.stdout
    assert not (claude / "skills" / "end-session").exists()
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")


def test_our_link_is_removed_when_the_account_gets_a_skill_of_that_name(tmp_path):
    setup, claude = make_setup(tmp_path)
    link(setup, claude)
    skill(claude / "skills" / "synced" / "bucket-1" / "resume", "resume")

    out = link(setup, claude)

    assert out.returncode == 1
    assert not (claude / "skills" / "resume").exists()
    assert (setup / "skills" / "resume" / "SKILL.md").is_file()  # only the link went


def test_a_name_line_in_the_body_of_a_synced_skill_does_not_count(tmp_path):
    setup, claude = make_setup(tmp_path)
    folder = claude / "skills" / "synced" / "bucket-1" / "docs"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: docs\n---\n\nExample:\n```yaml\nname: resume\n```\n", encoding="utf-8"
    )

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")


def test_a_junction_is_recognized_even_without_os_path_isjunction(tmp_path, monkeypatch):
    """os.path.isjunction exists only from Python 3.12, and islink() is False for a junction.
    Misread as a plain folder, a linked ~/.claude/scripts would be 'backed up' on every run."""
    import importlib.util

    import pytest

    if os.name != "nt":
        pytest.skip("junctions are Windows-only")
    setup, claude = make_setup(tmp_path)
    link(setup, claude)
    spec = importlib.util.spec_from_file_location("linker_under_test", LINKER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delattr(os.path, "isjunction", raising=False)

    assert mod.is_link(str(claude / "scripts"))
    assert not mod.is_link(str(claude / "skills" / "outro-skill"))
