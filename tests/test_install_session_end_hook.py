"""install_session_end_hook.py: add the SessionEnd hook to an existing settings.json, nothing else.

Run: uv run --with pytest pytest tests/
"""

import json
import os
import subprocess
import sys
from pathlib import Path

INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install_session_end_hook.py"


def setup_claude(tmp_path, settings=None):
    claude = tmp_path / ".claude"
    (claude / "scripts").mkdir(parents=True)
    (claude / "scripts" / "session_end_log.py").write_text("# stub\n", encoding="utf-8")
    if settings is not None:
        (claude / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return claude


def run(claude):
    return subprocess.run([sys.executable, str(INSTALLER)], env=dict(os.environ, CLAUDE_DIR=str(claude)),
                          capture_output=True, text=True, encoding="utf-8")


LOCAL_SETTINGS = {  # what months of use leave in a settings.json: must all survive
    "permissions": {"allow": ["Bash(git status:*)", "Bash(uv run:*)"]},
    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.ps1"}]}]},
    "language": "pt-BR",
}


def test_adds_the_hook_and_keeps_every_local_setting(tmp_path):
    claude = setup_claude(tmp_path, LOCAL_SETTINGS)

    out = run(claude)

    settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
    assert out.returncode == 0 and "instalado" in out.stdout
    assert settings["permissions"] == LOCAL_SETTINGS["permissions"]
    assert settings["hooks"]["PreToolUse"] == LOCAL_SETTINGS["hooks"]["PreToolUse"]
    assert settings["language"] == "pt-BR"
    command = settings["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
    assert sys.executable in command and str(claude / "scripts" / "session_end_log.py") in command
    assert len(list(claude.glob("settings.json.bak-*"))) == 1


def test_running_twice_changes_nothing(tmp_path):
    claude = setup_claude(tmp_path, LOCAL_SETTINGS)
    run(claude)
    first = (claude / "settings.json").read_bytes()

    out = run(claude)

    assert "já está instalado" in out.stdout
    assert (claude / "settings.json").read_bytes() == first
    assert len(list(claude.glob("settings.json.bak-*"))) == 1


def test_an_existing_mac_style_hook_counts_as_installed(tmp_path):
    claude = setup_claude(tmp_path, {"hooks": {"SessionEnd": [{"hooks": [
        {"type": "command", "command": "python3 /Users/x/.claude/scripts/session_end_log.py"}]}]}})

    out = run(claude)

    assert "já está instalado" in out.stdout
    assert not list(claude.glob("settings.json.bak-*"))


def test_other_session_end_hooks_are_kept(tmp_path):
    claude = setup_claude(tmp_path, {"hooks": {"SessionEnd": [{"hooks": [{"type": "command", "command": "other"}]}]}})

    run(claude)

    groups = json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]["SessionEnd"]
    assert groups[0]["hooks"][0]["command"] == "other" and len(groups) == 2


def test_a_broken_settings_json_is_left_untouched(tmp_path):
    claude = setup_claude(tmp_path)
    (claude / "settings.json").write_text('{"hooks": {', encoding="utf-8")

    out = run(claude)

    assert out.returncode != 0
    assert (claude / "settings.json").read_text(encoding="utf-8") == '{"hooks": {'


def test_refuses_when_the_hook_script_is_not_installed_yet(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text("{}", encoding="utf-8")

    out = run(claude)

    assert out.returncode == 1 and "Copie scripts/" in out.stdout
    assert (claude / "settings.json").read_text(encoding="utf-8") == "{}"


def test_a_hook_pinned_to_a_python_that_no_longer_exists_is_repaired_in_place(tmp_path):
    """install.ps1 run from an active venv pinned the hook to that venv's python.exe; once the
    venv was gone every SessionEnd failed, and re-running the installer said 'já está instalado'."""
    claude = setup_claude(tmp_path)
    gone = str(tmp_path / "gone-venv" / "Scripts" / "python.exe")
    stale = '"%s" "%s"' % (gone, claude / "scripts" / "session_end_log.py")
    (claude / "settings.json").write_text(json.dumps({"hooks": {"SessionEnd": [{"hooks": [
        {"type": "command", "command": stale, "timeout": 30}]}]}}), encoding="utf-8")

    out = run(claude)

    hooks = [h for g in json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]["SessionEnd"]
             for h in g["hooks"]]
    assert out.returncode == 0 and "reparado" in out.stdout, out.stdout
    assert len(hooks) == 1 and sys.executable in hooks[0]["command"] and gone not in hooks[0]["command"]
    assert hooks[0]["timeout"] == 30
    assert len(list(claude.glob("settings.json.bak-*"))) == 1
