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


def link(setup, claude, *args):
    env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_SETUP_DIR=str(setup))
    return subprocess.run([sys.executable, str(LINKER), *args], env=env, capture_output=True,
                          text=True, encoding="utf-8")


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

    assert (setup / "skills" / "end-session" / "SKILL.md").read_text(encoding="utf-8") == "fix local\n"


def test_running_twice_changes_nothing(tmp_path):
    setup, claude = make_setup(tmp_path)
    link(setup, claude)

    out = link(setup, claude)

    assert out.returncode == 0 and out.stdout.count("já ligado") == len(LINKED), out.stdout


def test_a_copy_identical_to_the_repo_is_backed_up_outside_skills_and_linked(tmp_path):
    """A backup left inside skills/ would load as a second 'resume' skill."""
    setup, claude = make_setup(tmp_path)
    (claude / "skills" / "resume").mkdir()
    (claude / "skills" / "resume" / "SKILL.md").write_bytes(b"resume do repo\r\n")  # CRLF: same content

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "skills" / "resume", setup / "skills" / "resume")
    assert sorted(p.name for p in (claude / "skills").iterdir()) == ["end-session", "outro-skill", "resume"]
    assert list((claude / "backups").rglob("SKILL.md"))


def test_a_copy_that_differs_from_the_repo_is_refused_and_left_alone(tmp_path):
    setup, claude = make_setup(tmp_path)
    (claude / "scripts" / "__pycache__").mkdir(parents=True)
    (claude / "scripts" / "__pycache__" / "x.pyc").write_bytes(b"\0")  # never counts
    (claude / "scripts" / "brain_sync.py").write_text("editado só aqui\n", encoding="utf-8")
    (claude / "scripts" / "so_aqui.py").write_text("x\n", encoding="utf-8")

    out = link(setup, claude)

    assert out.returncode == 1
    assert "brain_sync.py" in out.stdout and "so_aqui.py" in out.stdout and "x.pyc" not in out.stdout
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


def test_a_link_to_somewhere_else_is_repointed(tmp_path):
    setup, claude = make_setup(tmp_path)
    old = tmp_path / "old-checkout" / "scripts"
    old.mkdir(parents=True)
    link(old.parent, claude)  # scripts -> old checkout (skills missing there: skipped)

    out = link(setup, claude)

    assert out.returncode == 0, out.stdout
    assert points_to(claude / "scripts", setup / "scripts")
    assert old.is_dir()  # only the link was replaced, never the old target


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
