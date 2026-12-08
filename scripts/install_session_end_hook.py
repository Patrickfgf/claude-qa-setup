#!/usr/bin/env python3
"""install_session_end_hook.py — add the SessionEnd hook to an EXISTING ~/.claude/settings.json.

The hook runs session_end_log.py, which writes the session's auto-log to the vault and
starts brain_sync.py in the background. The Windows settings template never had it, so
on Windows the vault only synced when /resume or /end-session ran.

Why a script and not a template edit: the full installer rewrites settings.json from the
template, dropping every local change (permissions granted over months). This one edits
the file in place, keeps everything else, writes a timestamped backup first, and does
nothing when an equivalent hook is already there (safe to run twice).

The command uses the ABSOLUTE path of the Python running this script. On Windows,
"python"/"python3"/"py" on the PATH differ from machine to machine; the interpreter that
ran the installer is the one known to exist.

Usage:  python install_session_end_hook.py            (on Windows: py -3 install_session_end_hook.py)
Env override (for testing): CLAUDE_DIR.
"""

import json
import os
import shutil
import sys
from datetime import datetime

CLAUDE_DIR = os.environ.get("CLAUDE_DIR", os.path.join(os.path.expanduser("~"), ".claude"))
SETTINGS = os.path.join(CLAUDE_DIR, "settings.json")
HOOK_SCRIPT = os.path.join(CLAUDE_DIR, "scripts", "session_end_log.py")
STATUS_MESSAGE = "Gravando auto-log da sessao no obsidian-brain..."

# Same as brain_sync.py / memory_bridge.py: UTF-8 out, whatever the console or pipe is.
# A piped stdout on Windows is cp1252, and "não"/"já" arrived garbled to whoever read it.
for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if _reconf is not None:
        try:
            _reconf(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def hook_command():
    return '"%s" "%s"' % (sys.executable, HOOK_SCRIPT)


def already_installed(settings):
    return (_installed_hook(settings) or {}).get("command")


def _installed_hook(settings):
    """The SessionEnd hook entry (a dict inside settings) that runs session_end_log.py, or None.
    Entries of an unexpected shape are someone else's: skipped, never read as ours."""
    for group in (settings.get("hooks") or {}).get("SessionEnd") or []:
        if not isinstance(group, dict):
            continue
        for h in group.get("hooks") or []:
            if isinstance(h, dict) and "session_end_log.py" in str(h.get("command") or ""):
                return h
    return None


def atomic_write(path, text):
    """Write text to path through a tmp file and os.replace, so a crash never leaves half a
    file. A symlinked path is written through to its target (the link stays), and the old
    file's permission bits are kept: a settings.json made 0600 stays 0600."""
    path = os.path.realpath(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if os.path.exists(path):
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def _interpreter_is_gone(command):
    """True when the command starts with an ABSOLUTE interpreter path that no longer exists
    (a venv deleted after install.ps1 ran inside it). A bare name ("python3", the macOS
    style) is resolved by the shell at run time and counts as fine."""
    command = command.strip()
    if command.startswith('"'):
        exe = command[1:].split('"', 1)[0]
    else:
        exe = command.split(" ", 1)[0]
    return os.path.isabs(exe) and not os.path.isfile(exe)


def add_hook(settings):
    """Put the SessionEnd hook into settings (a dict, changed in place). Returns None when an
    equivalent hook was already there, else a line saying what was done. install.py calls it
    so the hook goes in the same write, and backup, as the rest of its settings."""
    existing = _installed_hook(settings)
    if existing is not None and not _interpreter_is_gone(existing.get("command") or ""):
        return None
    if existing is not None:
        old = existing["command"]
        existing["command"] = hook_command()  # in place: timeout, statusMessage and order kept
        return "reparado: o hook apontava para um Python que não existe mais (%s)" % old
    settings.setdefault("hooks", {}).setdefault("SessionEnd", []).append(
        {
            "hooks": [
                {
                    "type": "command",
                    "command": hook_command(),
                    "timeout": 30,
                    "statusMessage": STATUS_MESSAGE,
                }
            ]
        }
    )
    return "ok: hook SessionEnd instalado: %s" % hook_command()


def main():
    if not os.path.isfile(HOOK_SCRIPT):
        print(
            "ERRO: %s não existe. Copie scripts/ do claude-code-setup para ~/.claude antes."
            % HOOK_SCRIPT
        )
        return 1
    if os.path.isfile(SETTINGS):
        with open(SETTINGS, encoding="utf-8-sig") as fh:
            settings = json.load(fh)  # a broken settings.json stops here, untouched
    else:
        settings = {}
    done = add_hook(settings)
    if done is None:
        print("ok: o hook SessionEnd já está instalado: %s" % already_installed(settings))
        return 0
    if os.path.isfile(SETTINGS):
        backup = SETTINGS + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(SETTINGS, backup)
        print("backup: %s" % backup)
    if done.startswith("reparado"):
        print(done)
    os.makedirs(CLAUDE_DIR, exist_ok=True)
    atomic_write(SETTINGS, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    print("ok: hook SessionEnd instalado: %s" % hook_command())
    return 0


if __name__ == "__main__":
    sys.exit(main())
