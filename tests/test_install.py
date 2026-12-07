"""install.py: puts this setup into ~/.claude and creates the local-only work vault.

Every test runs install.py from a COPY of the repo in a temp dir, with CLAUDE_DIR,
BRAIN_DIR and HOME pointing at temp dirs: the junctions it creates then point at the
copy, never at this checkout, and nothing touches the real ~/.claude.

Run: python -m pytest tests/test_install.py
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def is_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _: False)(path)


@pytest.fixture(scope="session")
def setup_copy(tmp_path_factory):
    dst = tmp_path_factory.mktemp("setup") / "claude-qa-setup"
    shutil.copytree(
        REPO, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", "*.pyc")
    )
    return dst


@pytest.fixture
def home(tmp_path):
    return {"claude": tmp_path / ".claude", "brain": tmp_path / "obsidian-brain", "home": tmp_path}


def install(setup_copy, home, *args):
    env = dict(
        os.environ,
        CLAUDE_DIR=str(home["claude"]),
        BRAIN_DIR=str(home["brain"]),
        HOME=str(home["home"]),
        USERPROFILE=str(home["home"]),
    )
    env.pop("BRAIN_SETUP_DIR", None)
    return subprocess.run(
        [sys.executable, str(setup_copy / "install.py"), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def settings(home):
    return json.loads((home["claude"] / "settings.json").read_text(encoding="utf-8"))


def hook_commands(cfg, event):
    return [h["command"] for group in cfg.get("hooks", {}).get(event, []) for h in group["hooks"]]


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def test_a_fresh_install_copies_the_items_and_links_the_brain_stack(setup_copy, home):
    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    claude = home["claude"]
    for rel in (
        "CLAUDE.md",
        "agents/qa-expert.md",
        "skills/tdd-workflow/SKILL.md",
        "rules/common/testing.md",
        "commands/eda.md",
    ):
        assert (claude / rel).is_file(), rel
    assert not (claude / "agents" / "docker-expert.md").exists()  # optional packs are opt-in
    for rel in ("scripts", "skills/resume", "skills/end-session"):
        assert is_link(claude / rel), rel
        assert Path(os.path.realpath(claude / rel)) == (setup_copy / rel).resolve()


def test_settings_get_the_guard_the_session_log_and_the_setup_path(setup_copy, home):
    install(setup_copy, home)

    cfg = settings(home)
    assert cfg["env"]["BRAIN_SETUP_DIR"] == str(setup_copy)
    assert any("secret_guard.py" in c for c in hook_commands(cfg, "PreToolUse"))
    assert any("session_end_log.py" in c for c in hook_commands(cfg, "SessionEnd"))
    assert cfg["language"] == "pt"


def test_the_vault_is_a_local_git_repo_without_remote(setup_copy, home):
    install(setup_copy, home)

    brain = home["brain"]
    assert (brain / "Templates" / "template-daily.md").is_file()
    assert "merge=union" in (brain / ".gitattributes").read_text(encoding="utf-8")
    assert git(brain, "rev-list", "--count", "HEAD") == "1"
    assert git(brain, "remote") == ""


def test_running_twice_changes_nothing(setup_copy, home):
    install(setup_copy, home)
    first = (home["claude"] / "settings.json").read_bytes()

    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    assert (home["claude"] / "settings.json").read_bytes() == first
    assert not list((home["claude"] / "backups").glob("install-*"))
    assert git(home["brain"], "rev-list", "--count", "HEAD") == "1"


def test_the_users_own_settings_survive_the_merge(setup_copy, home):
    home["claude"].mkdir()
    (home["claude"] / "settings.json").write_text(
        json.dumps(
            {
                "theme": "light",
                "model": "custom",
                "permissions": {"allow": ["Bash(npm test:*)"]},
            }
        ),
        encoding="utf-8",
    )

    install(setup_copy, home)

    cfg = settings(home)
    assert (cfg["theme"], cfg["model"]) == ("light", "custom")
    assert "Bash(npm test:*)" in cfg["permissions"]["allow"]
    assert "Bash(git status:*)" in cfg["permissions"]["allow"]
    assert list(home["claude"].glob("settings.json.bak-*"))


def test_a_file_the_user_edited_is_backed_up_before_it_is_replaced(setup_copy, home):
    install(setup_copy, home)
    agent = home["claude"] / "agents" / "qa-expert.md"
    agent.write_text("minha versão\n", encoding="utf-8")

    install(setup_copy, home)

    assert agent.read_bytes() == (setup_copy / "agents" / "qa-expert.md").read_bytes()
    backups = list((home["claude"] / "backups").glob("install-*/agents/qa-expert.md"))
    assert [b.read_text(encoding="utf-8") for b in backups] == ["minha versão\n"]


def test_packs_are_installed_remembered_and_removed(setup_copy, home):
    docker_agent = home["claude"] / "agents" / "docker-expert.md"

    install(setup_copy, home, "--with", "docker")
    assert docker_agent.is_file()

    install(setup_copy, home)  # no --with: keeps the packs of the last install
    assert docker_agent.is_file()

    install(setup_copy, home, "--with", "none")
    assert not docker_agent.exists()


def test_an_unknown_pack_stops_before_writing_anything(setup_copy, home):
    out = install(setup_copy, home, "--with", "nao-existe")

    assert out.returncode != 0 and "nao-existe" in out.stdout + out.stderr
    assert not home["claude"].exists() and not home["brain"].exists()


def test_a_broken_settings_file_stops_before_writing_anything(setup_copy, home):
    home["claude"].mkdir()
    (home["claude"] / "settings.json").write_text("{quebrado", encoding="utf-8")

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert (home["claude"] / "settings.json").read_text(encoding="utf-8") == "{quebrado"
    assert sorted(p.name for p in home["claude"].iterdir()) == ["settings.json"]


def test_dry_run_writes_nothing(setup_copy, home):
    out = install(setup_copy, home, "--dry-run")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not home["claude"].exists() and not home["brain"].exists()


def test_an_existing_vault_with_a_remote_is_left_alone(setup_copy, home):
    brain = home["brain"]
    brain.mkdir()
    git(brain, "init", "-q")
    git(brain, "remote", "add", "origin", "https://example.com/brain.git")

    out = install(setup_copy, home)

    assert "remote" in out.stdout
    assert git(brain, "remote") == "origin"
    assert not (brain / "Templates").exists()


def test_a_refused_link_does_not_leave_a_hook_that_blocks_every_command(setup_copy, home):
    scripts = home["claude"] / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "company_tool.py").write_text("x = 1\n", encoding="utf-8")  # differs from the repo: refused

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert "secret_guard" in out.stdout  # the user is told the guard was NOT installed
    cfg = settings(home) if (home["claude"] / "settings.json").exists() else {}
    assert not any("secret_guard.py" in c for c in hook_commands(cfg, "PreToolUse"))
    assert (scripts / "company_tool.py").read_text(encoding="utf-8") == "x = 1\n"


def test_the_vault_commit_ignores_signing_and_hooks_from_the_global_git_config(setup_copy, home, tmp_path):
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = gpg-that-does-not-exist\n", encoding="utf-8")
    env_home = dict(home)

    out = subprocess.run([sys.executable, str(setup_copy / "install.py")], capture_output=True, text=True,
                         encoding="utf-8", env=dict(os.environ, CLAUDE_DIR=str(env_home["claude"]),
                                                    BRAIN_DIR=str(env_home["brain"]), HOME=str(tmp_path),
                                                    USERPROFILE=str(tmp_path), GIT_CONFIG_GLOBAL=str(cfg)))

    assert out.returncode == 0, out.stdout + out.stderr
    assert git(home["brain"], "rev-list", "--count", "HEAD") == "1"


def test_a_vault_left_without_commits_is_reported(setup_copy, home):
    home["brain"].mkdir()
    git(home["brain"], "init", "-q")

    out = install(setup_copy, home)

    assert "nenhum commit" in out.stdout


def test_settings_that_are_not_an_object_stop_before_writing_anything(setup_copy, home):
    home["claude"].mkdir()
    (home["claude"] / "settings.json").write_text("[]", encoding="utf-8")

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert sorted(p.name for p in home["claude"].iterdir()) == ["settings.json"]


def test_packs_can_be_given_as_separate_words(setup_copy, home):
    """PowerShell 5.1 turns an unquoted `jira,docker` into two arguments."""
    out = install(setup_copy, home, "--with", "jira", "docker")

    assert out.returncode == 0, out.stdout + out.stderr
    assert (home["claude"] / "agents" / "docker-expert.md").is_file()
    assert (home["claude"] / "commands" / "jira.md").is_file()
