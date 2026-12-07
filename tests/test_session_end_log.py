"""session_end_log.py (the SessionEnd hook) and the one project-name rule everyone shares.

The hook, /resume and /end-session each had their own copy of "which project is this":
the hook walked up from the cwd for .brain-project and fell back to the cwd's basename,
the skills looked only at the repo root and fell back to the root's basename. A session
in a subfolder then logged under two names. Now the skills ask this script
(--project-name), so there is one rule.

Run: uv run --with pytest pytest tests/
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "session_end_log.py"
TODAY = time.strftime("%Y-%m-%d")


def run_hook(home, cwd, **env):
    e = dict(os.environ, HOME=str(home), USERPROFILE=str(home), BRAIN_SYNC_DISABLE="1")
    e.pop("BRAIN_DIR", None)
    e.update(env)
    payload = json.dumps({"cwd": str(cwd), "reason": "exit"}, ensure_ascii=False).encode("utf-8")
    subprocess.run([sys.executable, str(HOOK)], input=payload, env=e, check=True, capture_output=True)


def project_name(cwd):
    p = subprocess.run([sys.executable, str(HOOK), "--project-name", str(cwd)],
                       capture_output=True, text=True, encoding="utf-8", check=True)
    return p.stdout.strip()


def make_repo(tmp_path, name="meu-repo", marker=None, marker_dir=""):
    repo = tmp_path / name
    (repo / ".git").mkdir(parents=True)
    if marker:
        (repo / marker_dir).mkdir(parents=True, exist_ok=True)
        (repo / marker_dir / ".brain-project").write_text(marker + "\n", encoding="utf-8")
    return repo


def make_vault(home):
    vault = home / "obsidian-brain"
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    return vault


# ------------------------------------------------------------------ the one rule

def test_the_marker_at_the_repo_root_names_the_project_from_any_subfolder(tmp_path):
    repo = make_repo(tmp_path, marker="nome-canonico")
    (repo / "site" / "deep").mkdir(parents=True)

    assert project_name(repo / "site" / "deep") == "nome-canonico"


def test_a_marker_in_a_subfolder_wins_for_sessions_under_it(tmp_path):
    repo = make_repo(tmp_path, marker="subprojeto", marker_dir="apps/foo")
    (repo / "apps" / "foo" / "deep").mkdir(parents=True)

    assert project_name(repo / "apps" / "foo" / "deep") == "subprojeto"


def test_without_a_marker_the_repo_root_names_it_not_the_subfolder(tmp_path):
    repo = make_repo(tmp_path, name="tcc-bitcoin")
    (repo / "scripts").mkdir()

    assert project_name(repo / "scripts") == "tcc-bitcoin"


def test_the_hook_logs_a_subfolder_session_under_the_repo_name(tmp_path):
    home = tmp_path / "home"
    vault = make_vault(home)
    repo = make_repo(tmp_path, name="tcc-bitcoin")
    (repo / "scripts").mkdir()

    run_hook(home, repo / "scripts")

    assert (vault / "logs" / "tcc-bitcoin" / (TODAY + ".md")).exists()
    assert not (vault / "logs" / "scripts").exists()


# ------------------------------------------------------------------ the vault must be the real one

def test_without_a_cloned_vault_the_hook_writes_nothing(tmp_path):
    """It used to create ~/obsidian-brain as a plain folder, which then blocked `git clone`."""
    home = tmp_path / "home"
    home.mkdir()

    run_hook(home, make_repo(tmp_path))

    assert not (home / "obsidian-brain").exists()


def test_a_plain_folder_where_the_vault_should_be_is_left_alone(tmp_path):
    home = tmp_path / "home"
    (home / "obsidian-brain").mkdir(parents=True)

    run_hook(home, make_repo(tmp_path))

    assert list((home / "obsidian-brain").iterdir()) == []


# ------------------------------------------------------------------ the hook's own time budget

def test_with_the_time_budget_spent_the_git_probes_are_skipped_and_the_log_still_written(tmp_path):
    """Three git probes of up to 10s each plus the sync launch could pass the hook's 30s."""
    home = tmp_path / "home"
    vault = make_vault(home)

    repo = tmp_path / "lento"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)  # a real branch to hide

    run_hook(home, repo, BRAIN_HOOK_BUDGET_S="0")

    text = (vault / "logs" / "lento" / (TODAY + ".md")).read_text(encoding="utf-8")
    assert "Sessao encerrada" in text and "**Branch:** ?" in text
