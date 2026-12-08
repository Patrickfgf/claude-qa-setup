"""install.py: the session-log flow, two planning skills and the status line, put into ~/.claude
without touching what the work account brought with it.

Every test runs install.py from a COPY of the repo in a temp dir, with CLAUDE_DIR,
BRAIN_DIR, HOME and the organization's skill folder pointing at temp dirs: the links it
creates then point at the copy, never at this checkout, and nothing touches the real
~/.claude or /etc/claude-code.

Run: python -m pytest tests/test_install.py
"""

import hashlib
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
    return {
        "claude": tmp_path / ".claude",
        "brain": tmp_path / "obsidian-brain",
        "home": tmp_path,
        "managed": tmp_path / "etc-claude-code-skills",
    }


def install(setup_copy, home, *args, **extra_env):
    env = dict(
        os.environ,
        CLAUDE_DIR=str(home["claude"]),
        BRAIN_DIR=str(home["brain"]),
        HOME=str(home["home"]),
        USERPROFILE=str(home["home"]),
        CLAUDE_MANAGED_SKILLS_DIR=str(home["managed"]),
        **extra_env,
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


def write_settings(home, cfg):
    home["claude"].mkdir(parents=True, exist_ok=True)
    (home["claude"] / "settings.json").write_text(json.dumps(cfg), encoding="utf-8")


def hook_commands(cfg, event):
    return [h["command"] for group in cfg.get("hooks", {}).get(event, []) for h in group["hooks"]]


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def skill(folder, name, body="da empresa\n"):
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: %s\n---\n\n%s" % (name, body), encoding="utf-8")
    return folder / "SKILL.md"


# ------------------------------------------------------------------ what gets installed


def test_a_fresh_install_copies_the_two_skills_and_links_the_session_flow(setup_copy, home):
    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    claude = home["claude"]
    for rel in (
        "skills/brainstorming/SKILL.md",
        "skills/brainstorming/LICENSE",
        "skills/brainstorming/scripts/start-server.sh",
        "skills/writing-plans/SKILL.md",
        "skills/writing-plans/LICENSE",
    ):
        assert (claude / rel).is_file(), rel
    for rel in ("scripts", "skills/resume", "skills/end-session"):
        assert is_link(claude / rel), rel
        assert Path(os.path.realpath(claude / rel)) == (setup_copy / rel).resolve()


def test_nothing_else_lands_in_the_claude_folder(setup_copy, home):
    install(setup_copy, home)

    top = {p.name for p in home["claude"].iterdir()}
    assert top == {"skills", "scripts", "settings.json", ".claude-qa-setup.json"}
    assert {p.name for p in (home["claude"] / "skills").iterdir()} == {
        "brainstorming",
        "writing-plans",
        "resume",
        "end-session",
    }


def test_settings_get_only_the_setup_path_the_status_line_and_the_session_log(setup_copy, home):
    install(setup_copy, home)

    cfg = settings(home)
    assert set(cfg) == {"env", "statusLine", "hooks"}
    assert cfg["env"] == {"BRAIN_SETUP_DIR": str(setup_copy), "BRAIN_LOCAL_ONLY": "1"}
    assert set(cfg["hooks"]) == {"SessionEnd"}
    assert any("session_end_log.py" in c for c in hook_commands(cfg, "SessionEnd"))
    status = cfg["statusLine"]
    assert status["type"] == "command" and status["refreshInterval"] == 10
    assert sys.executable in status["command"]
    assert str(home["claude"] / "scripts" / "statusline.py") in status["command"]


def test_the_configured_status_line_runs(setup_copy, home):
    install(setup_copy, home)
    command = settings(home)["statusLine"]["command"]
    payload = {
        "model": {"display_name": "Opus 5.5"},
        "workspace": {"current_dir": str(home["home"])},
    }

    out = subprocess.run(
        command, shell=True, input=json.dumps(payload).encode("utf-8"), capture_output=True
    )

    assert out.returncode == 0, out.stderr
    assert "🍎 Opus 5.5" in out.stdout.decode("utf-8")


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
    assert not (home["claude"] / "backups").exists()
    assert not list(home["claude"].glob("settings.json.bak-*"))
    assert git(home["brain"], "rev-list", "--count", "HEAD") == "1"


def test_dry_run_writes_nothing(setup_copy, home):
    out = install(setup_copy, home, "--dry-run")

    assert out.returncode == 0, out.stdout + out.stderr
    assert not home["claude"].exists() and not home["brain"].exists()


# ------------------------------------------------------------------ the user's own settings


def test_the_users_own_settings_survive(setup_copy, home):
    write_settings(
        home,
        {
            "theme": "light",
            "model": "opus",
            "env": {"FOO": "1"},
            "permissions": {"allow": ["Bash(npm test:*)"]},
            "hooks": {
                "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "x"}]}]
            },
        },
    )

    install(setup_copy, home)

    cfg = settings(home)
    assert (cfg["theme"], cfg["model"]) == ("light", "opus")
    assert cfg["env"] == {
        "FOO": "1",
        "BRAIN_SETUP_DIR": str(setup_copy),
        "BRAIN_LOCAL_ONLY": "1",
    }
    assert cfg["permissions"] == {"allow": ["Bash(npm test:*)"]}
    assert hook_commands(cfg, "PreToolUse") == ["x"]
    assert list(home["claude"].glob("settings.json.bak-*"))


def test_a_status_line_already_there_is_kept(setup_copy, home):
    theirs = {"type": "command", "command": "ccstatusline", "padding": 0}
    write_settings(home, {"statusLine": theirs})

    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    assert settings(home)["statusLine"] == theirs
    assert "statusLine: já havia uma" in out.stdout


def test_our_status_line_follows_a_moved_interpreter_and_keeps_the_users_keys(setup_copy, home):
    script = home["claude"] / "scripts" / "statusline.py"
    write_settings(
        home,
        {
            "statusLine": {
                "type": "command",
                "command": '"/old/python3" "%s"' % script,
                "padding": 2,
            }
        },
    )

    install(setup_copy, home)

    status = settings(home)["statusLine"]
    assert status["command"] == '"%s" "%s"' % (sys.executable, script)
    assert status["padding"] == 2


def test_a_broken_settings_file_stops_before_writing_anything(setup_copy, home):
    home["claude"].mkdir()
    (home["claude"] / "settings.json").write_text("{quebrado", encoding="utf-8")

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert (home["claude"] / "settings.json").read_text(encoding="utf-8") == "{quebrado"
    assert sorted(p.name for p in home["claude"].iterdir()) == ["settings.json"]


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '{"env": "x"}',
        '{"env": null}',
        '{"hooks": {"SessionEnd": "x"}}',
        '{"hooks": {"SessionEnd": ["echo hi"]}}',
        '{"hooks": {"SessionEnd": [{"hooks": ["echo hi"]}]}}',
    ],
)
def test_settings_of_a_shape_it_cannot_read_stop_before_writing_anything(setup_copy, home, text):
    home["claude"].mkdir()
    (home["claude"] / "settings.json").write_text(text, encoding="utf-8")

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert sorted(p.name for p in home["claude"].iterdir()) == ["settings.json"]


# ------------------------------------------------------------------ skills of the account


def test_a_skill_the_account_syncs_keeps_its_name_and_ours_is_skipped(setup_copy, home):
    synced = skill(
        home["claude"] / "skills" / "synced" / "bucket-1" / "brainstorming", "brainstorming"
    )
    before = synced.read_bytes()

    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    assert "pulado: skill brainstorming" in out.stdout
    assert not (home["claude"] / "skills" / "brainstorming").exists()
    assert synced.read_bytes() == before
    assert (home["claude"] / "skills" / "writing-plans" / "SKILL.md").is_file()


def test_a_skill_folder_someone_else_made_is_left_alone(setup_copy, home):
    theirs = skill(home["claude"] / "skills" / "writing-plans", "writing-plans")
    before = theirs.read_bytes()

    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    assert theirs.read_bytes() == before
    assert sorted(p.name for p in theirs.parent.iterdir()) == ["SKILL.md"]
    assert not (home["claude"] / "backups").exists()


def test_a_skill_the_organization_installs_later_removes_our_earlier_copy(setup_copy, home):
    install(setup_copy, home)
    skill(home["managed"] / "writing-plans", "writing-plans")

    out = install(setup_copy, home)

    assert out.returncode == 0, out.stdout + out.stderr
    assert not (home["claude"] / "skills" / "writing-plans").exists()
    assert (home["claude"] / "skills" / "brainstorming" / "SKILL.md").is_file()


def test_a_file_the_user_edited_is_backed_up_before_it_is_replaced(setup_copy, home):
    install(setup_copy, home)
    ours = home["claude"] / "skills" / "writing-plans" / "SKILL.md"
    ours.write_text("minha versão\n", encoding="utf-8")

    install(setup_copy, home)

    assert ours.read_bytes() == (setup_copy / "skills" / "writing-plans" / "SKILL.md").read_bytes()
    backups = list((home["claude"] / "backups").glob("install-*/skills/writing-plans/SKILL.md"))
    assert [b.read_text(encoding="utf-8") for b in backups] == ["minha versão\n"]


def test_a_file_the_user_added_to_our_skill_survives(setup_copy, home):
    install(setup_copy, home)
    notes = home["claude"] / "skills" / "brainstorming" / "minhas-notas.md"
    notes.write_text("x\n", encoding="utf-8")

    install(setup_copy, home)

    assert notes.read_text(encoding="utf-8") == "x\n"


def test_files_of_an_older_install_that_the_repo_dropped_are_removed(setup_copy, home):
    old = home["claude"] / "agents" / "qa-expert.md"
    old.parent.mkdir(parents=True)
    old.write_text("agent\n", encoding="utf-8")
    digest = hashlib.sha256(old.read_bytes()).hexdigest()
    (home["claude"] / ".claude-qa-setup.json").write_text(
        json.dumps({"files": {"agents/qa-expert.md": digest}}), encoding="utf-8"
    )

    install(setup_copy, home)

    assert not old.exists()
    assert not list((home["claude"] / "backups").rglob("qa-expert.md"))  # unedited: no backup


# ------------------------------------------------------------------ links and vault problems


def test_a_refused_link_is_reported_and_no_status_line_points_at_a_missing_script(setup_copy, home):
    scripts = home["claude"] / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "company_tool.py").write_text("x = 1\n", encoding="utf-8")  # differs: refused

    out = install(setup_copy, home)

    assert out.returncode != 0
    assert "statusLine NÃO configurada" in out.stdout
    assert "statusLine" not in settings(home)
    assert (scripts / "company_tool.py").read_text(encoding="utf-8") == "x = 1\n"


def test_an_existing_vault_with_a_remote_is_left_alone(setup_copy, home):
    brain = home["brain"]
    brain.mkdir()
    git(brain, "init", "-q")
    git(brain, "remote", "add", "origin", "https://example.com/brain.git")

    out = install(setup_copy, home)

    assert "remote" in out.stdout
    assert git(brain, "remote") == "origin"
    assert not (brain / "Templates").exists()


def test_the_vault_commit_ignores_signing_and_hooks_from_the_global_git_config(setup_copy, home):
    cfg = home["home"] / "gitconfig"
    cfg.write_text(
        "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = gpg-that-does-not-exist\n", encoding="utf-8"
    )

    out = install(setup_copy, home, GIT_CONFIG_GLOBAL=str(cfg))

    assert out.returncode == 0, out.stdout + out.stderr
    assert git(home["brain"], "rev-list", "--count", "HEAD") == "1"


def test_later_vault_commits_work_without_a_global_identity_and_with_signing_on(setup_copy, home):
    """brain_sync commits to the vault at every session end with a plain git commit: the
    vault's own config must carry what the first commit needed."""
    cfg = home["home"] / "gitconfig"
    cfg.write_text(
        "[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = gpg-that-does-not-exist\n", encoding="utf-8"
    )
    git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    git_env.update(HOME=str(home["home"]), GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1")
    install(setup_copy, home, GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1")
    (home["brain"] / "logs").mkdir()
    (home["brain"] / "logs" / "nota.md").write_text("x\n", encoding="utf-8")

    def vault_git(*args):  # a plain commit, as brain_sync.commit_local runs it
        return subprocess.run(
            ["git", "-C", str(home["brain"]), *args], env=git_env, capture_output=True, text=True
        )

    added, committed = vault_git("add", "-A"), vault_git("commit", "-q", "-m", "log")

    assert added.returncode == 0 and committed.returncode == 0, committed.stderr
    assert git(home["brain"], "rev-list", "--count", "HEAD") == "2"
    assert git(home["brain"], "config", "--local", "user.email") == "brain@localhost"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits and symlinks")
def test_a_private_settings_file_stays_private(setup_copy, home):
    write_settings(home, {"env": {"TOKEN": "sintetico"}})
    (home["claude"] / "settings.json").chmod(0o600)

    install(setup_copy, home)

    assert (home["claude"] / "settings.json").stat().st_mode & 0o777 == 0o600
    assert settings(home)["env"]["TOKEN"] == "sintetico"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits and symlinks")
def test_a_symlinked_settings_file_stays_a_link_and_its_target_is_updated(setup_copy, home):
    dotfiles = home["home"] / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
    home["claude"].mkdir()
    (home["claude"] / "settings.json").symlink_to(dotfiles / "settings.json")

    install(setup_copy, home)

    assert (home["claude"] / "settings.json").is_symlink()
    target = json.loads((dotfiles / "settings.json").read_text(encoding="utf-8"))
    assert target["theme"] == "dark" and "statusLine" in target


def test_a_failure_after_the_copy_still_leaves_the_skills_known_as_ours(setup_copy, home):
    """The vault step fails (a FILE where the vault folder goes); the next run must still
    update our copies instead of taking them for someone else's."""
    home["brain"].write_text("não é pasta\n", encoding="utf-8")
    install(setup_copy, home)
    ours = home["claude"] / "skills" / "writing-plans" / "SKILL.md"
    ours.write_text("editado\n", encoding="utf-8")
    home["brain"].unlink()

    out = install(setup_copy, home)

    assert "pulado" not in out.stdout, out.stdout
    assert ours.read_bytes() == (setup_copy / "skills" / "writing-plans" / "SKILL.md").read_bytes()


def test_a_vault_left_without_commits_is_reported(setup_copy, home):
    home["brain"].mkdir()
    git(home["brain"], "init", "-q")

    out = install(setup_copy, home)

    assert "nenhum commit" in out.stdout
