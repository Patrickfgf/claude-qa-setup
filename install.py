#!/usr/bin/env python3
"""install.py — put the session-log flow, two planning skills and the status line into ~/.claude.

Made for a work notebook whose Claude account comes with skills and settings of its own:
nothing this installer did not put there is ever replaced or removed.

In order, and only after every check passed (nothing is written before that):
  1. copies the skills brainstorming and writing-plans into ~/.claude/skills. A skill is
     skipped, untouched, when ~/.claude/skills has a folder of that name this installer did
     not create, or when the account (skills/synced) or the organization (/etc/claude-code)
     has a skill of that name; in that last case a copy installed here before is removed,
     so the account's skill keeps its name. A file this installer put there and you edited
     goes to ~/.claude/backups/install-<stamp>/ before it is replaced.
  2. links ~/.claude/scripts, skills/resume and skills/end-session INTO this repo
     (scripts/link_sync_stack.py, same rules): they run from the checkout, so a `git pull`
     here, or /resume, updates them.
  3. in ~/.claude/settings.json, and nothing else there, in one write: env.BRAIN_SETUP_DIR,
     env.BRAIN_LOCAL_ONLY=1 (brain_sync then never fetches or pushes the vault), the
     statusLine (only when there is none, or it is this setup's) and the SessionEnd hook
     (same rule as scripts/install_session_end_hook.py). The old file is kept next to it,
     with its permission bits; a symlinked settings.json stays a link.
  4. creates ~/obsidian-brain as a LOCAL git repo with no remote, with the commit settings
     later syncs need in its own config. An existing vault is never changed; if it has a
     remote, you are warned (and BRAIN_LOCAL_ONLY keeps the sync from using it).

Usage:  python3 install.py [--dry-run]
Env overrides (for testing): CLAUDE_DIR, BRAIN_DIR, CLAUDE_MANAGED_SKILLS_DIR.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

REPO = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(REPO, "scripts"))
# The same rules as the linker and as the stand-alone hook installer.
from install_session_end_hook import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    HOOK_SCRIPT,
    add_hook,
    atomic_write,
)
from link_sync_stack import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    is_link,
    org_skill_names,
)

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.environ.get("CLAUDE_DIR") or os.path.join(HOME, ".claude")
BRAIN_DIR = os.environ.get("BRAIN_DIR") or os.path.join(HOME, "obsidian-brain")
SETTINGS = os.path.join(CLAUDE_DIR, "settings.json")
MANIFEST = os.path.join(CLAUDE_DIR, ".claude-qa-setup.json")
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
BACKUP_DIR = os.path.join(CLAUDE_DIR, "backups", "install-" + STAMP)
STATUS_SCRIPT = os.path.join(CLAUDE_DIR, "scripts", "statusline.py")
STATUS_REFRESH_S = 10  # the line also refreshes while idle, so the git counts stay current
LINKED_SKILLS = ("resume", "end-session")  # installed by link_sync_stack.py
SKIPPED_DIRS = {"__pycache__", ".pytest_cache"}
VAULT_IDENTITY = (("user.name", "obsidian-brain"), ("user.email", "brain@localhost"))
NEXT_STEPS = """
Próximos passos:
  - Feche e abra o Claude Code (no VS Code: Developer: Reload Window) para carregar as skills,
    o hook e a status line.
  - /resume no começo e /end-session no fim de cada sessão de trabalho.
"""


class SetupError(Exception):
    pass


def say(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ checks (no writes)


def read_json(path, what):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except ValueError as exc:
        raise SetupError(
            "%s inválido (%s): %s. Corrija o arquivo e rode de novo." % (what, path, exc)
        )


def settings_shape_ok(user):
    """The parts of settings.json this installer reads or writes have the shape Claude Code
    documents. Checked before any write: a shape it cannot read stops the run untouched,
    instead of crashing halfway with the skills copied and no manifest."""
    if not isinstance(user, dict) or not isinstance(user.get("env", {}), dict):
        return False
    hooks = user.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.get("SessionEnd", []), list):
        return False
    for group in hooks.get("SessionEnd", []):
        if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
            return False
        if not all(isinstance(h, dict) for h in group.get("hooks", [])):
            return False
    return True


def preflight():
    """Everything that can fail before a write: (user settings, manifest)."""
    if sys.version_info < (3, 8):
        raise SetupError("precisa de Python 3.8 ou mais novo")
    if shutil.which("git") is None:
        raise SetupError("git não encontrado no PATH")
    user = read_json(SETTINGS, "settings.json")
    user = {} if user is None else user
    if not settings_shape_ok(user):
        raise SetupError(
            "%s precisa ser um objeto JSON ({...}), com env e hooks objetos e hooks.SessionEnd "
            'uma lista de {"hooks": [{...}]}. Corrija e rode de novo.' % SETTINGS
        )
    try:
        manifest = read_json(MANIFEST, "manifesto do instalador") or {}
    except SetupError as exc:
        say("AVISO: %s Sigo como instalação nova." % exc)
        manifest = {}
    return user, manifest


# ------------------------------------------------------------------ 1. copied skills


def walk(root, prefix):
    """{'prefix/relative/path': absolute path} of the files under root."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIPPED_DIRS)
        for name in filenames:
            if not name.endswith(".pyc"):
                src = os.path.join(dirpath, name)
                found[prefix + "/" + os.path.relpath(src, root).replace(os.sep, "/")] = src
    return found


def own_skills():
    root = os.path.join(REPO, "skills")
    return sorted(
        d
        for d in os.listdir(root)
        if os.path.isdir(os.path.join(root, d)) and d not in LINKED_SKILLS
    )


def sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dest_of(rel):
    return os.path.join(CLAUDE_DIR, *rel.split("/"))


def inside_claude_dir(dest):
    """False when dest would land outside ~/.claude, e.g. through the link of a linked skill."""
    root = os.path.realpath(CLAUDE_DIR)
    parent = os.path.realpath(os.path.dirname(dest))
    return parent == root or parent.startswith(root + os.sep)


def skill_conflict(name, previous, org):
    """(kind, why) when skill `name` must not be installed, else None. kind 'org': the account
    or the organization has a skill of that name; 'theirs': the folder is someone else's."""
    if name in org:
        return "org", "a conta ou a organização já tem uma skill '%s'" % name
    dest = dest_of("skills/" + name)
    if is_link(dest) or (os.path.exists(dest) and not os.path.isdir(dest)):
        return "theirs", "%s já existe e não foi este instalador que pôs" % dest
    present = walk(dest, "skills/" + name) if os.path.isdir(dest) else {}
    if present and not any(rel in previous for rel in present):
        return "theirs", "%s já existe e não foi este instalador que pôs" % dest
    return None


def backup(dest, rel, dry):
    target = os.path.join(BACKUP_DIR, *rel.split("/"))
    say("backup: %s -> %s" % (dest, target))
    if not dry:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(dest, target)


def copy_files(files, previous, dry):
    """Install files; returns ({rel: sha} now installed, counts)."""
    installed, counts = {}, {"novos": 0, "atualizados": 0, "iguais": 0}
    for rel, src in sorted(files.items()):
        dest = dest_of(rel)
        if not inside_claude_dir(dest) or os.path.isdir(dest):
            say("RECUSADO: %s (fora de %s, ou é uma pasta)" % (dest, CLAUDE_DIR))
            continue
        digest = sha(src)
        if os.path.isfile(dest):
            current = sha(dest)
            if current == digest:
                installed[rel], counts["iguais"] = digest, counts["iguais"] + 1
                continue
            if previous.get(rel) != current:  # edited by you, or there before this installer
                backup(dest, rel, dry)
            counts["atualizados"] += 1
        else:
            counts["novos"] += 1
        if not dry:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(src, dest)
        installed[rel] = digest
    return installed, counts


def install_skills(previous, dry):
    """Copy the skills that may be installed; returns (wanted files, installed, counts,
    skipped skills, prefixes that are someone else's and must not be touched)."""
    org = org_skill_names(CLAUDE_DIR)
    files, skipped, theirs = {}, [], []
    for name in own_skills():
        conflict = skill_conflict(name, previous, org)
        if conflict:
            kind, why = conflict
            say("pulado: skill %s (%s); não mexi nela." % (name, why))
            skipped.append(name)
            if kind == "theirs":
                theirs.append("skills/%s/" % name)
            continue
        files.update(walk(os.path.join(REPO, "skills", name), "skills/" + name))
    installed, counts = copy_files(files, previous, dry)
    return files, installed, counts, skipped, theirs


def remove_dropped(files, previous, dry, theirs):
    """Remove what a previous install put here and is no longer wanted; returns the count.
    Never under a folder that is someone else's (`theirs`)."""
    removed = 0
    for rel in sorted(set(previous) - set(files)):
        dest = dest_of(rel)
        if any(rel.startswith(p) for p in theirs):
            continue
        if not os.path.isfile(dest) or not inside_claude_dir(dest):
            continue
        if sha(dest) != previous[rel]:
            backup(dest, rel, dry)
        if not dry:
            os.remove(dest)
            prune(os.path.dirname(dest))
        removed += 1
    return removed


def prune(path):
    """Remove empty folders up to, not including, the top folders of ~/.claude."""
    root = os.path.realpath(CLAUDE_DIR)
    while (
        os.path.isdir(path)
        and not os.path.islink(path)
        and not os.listdir(path)
        and os.path.realpath(os.path.dirname(path)) != root
    ):
        os.rmdir(path)
        path = os.path.dirname(path)


# ------------------------------------------------------------------ 2-3. links and settings


def run_script(name, *extra, dry):
    cmd = [sys.executable, os.path.join(REPO, "scripts", name), *extra]
    if dry:
        say("rodaria: %s" % " ".join(cmd))
        return 0
    env = dict(os.environ, CLAUDE_DIR=CLAUDE_DIR, BRAIN_SETUP_DIR=REPO)
    return subprocess.run(cmd, env=env).returncode


def status_command():
    """Absolute paths: the interpreter that ran the installer is the one known to exist, and
    a status line runs where PATH may lack what an interactive shell adds to it."""
    return '"%s" "%s"' % (sys.executable, STATUS_SCRIPT)


def configured(cfg, links_ready):
    """(copy of the user's settings with what this setup needs, notes, failures). Only
    env.BRAIN_SETUP_DIR, env.BRAIN_LOCAL_ONLY, statusLine and the SessionEnd hook change, in
    one write. Neither the status line nor the hook is pointed at a script the links failed
    to put in place."""
    cfg = json.loads(json.dumps(cfg))
    notes, failures = [], []
    env = cfg.setdefault("env", {})
    env["BRAIN_SETUP_DIR"] = REPO
    env["BRAIN_LOCAL_ONLY"] = "1"  # brain_sync never fetches or pushes the work vault
    if links_ready:
        done = add_hook(cfg)
        if done:
            say(done)
    else:
        failures.append("hook SessionEnd NÃO instalado (%s não existe)" % HOOK_SCRIPT)
    current = cfg.get("statusLine")
    if isinstance(current, dict) and STATUS_SCRIPT in str(current.get("command", "")):
        # ours, from an earlier install: only the interpreter path may have changed
        cfg["statusLine"] = dict(current, command=status_command())
    elif current is not None:
        notes.append(
            "statusLine: já havia uma no settings.json e ela ficou. Para usar a deste setup, "
            "troque o command por: %s" % status_command()
        )
    elif not links_ready:
        failures.append(
            "statusLine NÃO configurada (%s não existe: os links falharam)" % STATUS_SCRIPT
        )
    else:
        cfg["statusLine"] = {
            "type": "command",
            "command": status_command(),
            "padding": 0,
            "refreshInterval": STATUS_REFRESH_S,
        }
    return cfg, notes, failures


def write_json(path, data, dry, backup_old=False):
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    old = None
    if os.path.isfile(path):
        with open(path, encoding="utf-8-sig") as fh:
            old = fh.read()
    if old == text:
        return False
    if dry:
        say("atualizaria: %s" % path)
        return True
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old is not None and backup_old:
        shutil.copy2(path, path + ".bak-" + STAMP)
        say("backup: %s.bak-%s" % (path, STAMP))
    atomic_write(path, text)  # keeps the file's mode, and a symlink to it
    return True


# ------------------------------------------------------------------ 4. vault


def git(cwd, *args):
    out = subprocess.run(
        ["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8"
    )
    return out.returncode, out.stdout.strip()


def ensure_vault(dry):
    if os.path.lexists(BRAIN_DIR) and not os.path.isdir(BRAIN_DIR):
        raise SetupError("%s existe e não é uma pasta; não mexi nele" % BRAIN_DIR)
    if os.path.isdir(BRAIN_DIR):
        if not os.path.isdir(os.path.join(BRAIN_DIR, ".git")):
            say(
                "AVISO: %s existe mas não é repositório git; o sync do brain precisa de git. "
                'Não mexi nele. Para usar: git -C "%s" init' % (BRAIN_DIR, BRAIN_DIR)
            )
            return
        rc, _ = git(BRAIN_DIR, "rev-parse", "--verify", "-q", "HEAD")
        if rc != 0:
            say(
                "AVISO: o vault %s não tem nenhum commit (instalação interrompida?). Se ele estiver "
                "vazio, apague a pasta e rode o install.py de novo." % BRAIN_DIR
            )
        _, remotes = git(BRAIN_DIR, "remote")
        if remotes:
            say(
                "AVISO: o vault %s tem remote (%s). Não mexi nele, e o sync não busca nem envia "
                "nada (BRAIN_LOCAL_ONLY=1), para dados da empresa não saírem da máquina. Para "
                'tirar o aviso: git -C "%s" remote remove origin'
                % (BRAIN_DIR, remotes.replace("\n", ", "), BRAIN_DIR)
            )
        else:
            say("vault: %s já existe (git local, sem remote)" % BRAIN_DIR)
        return
    if dry:
        say("criaria o vault em %s (git local, sem remote)" % BRAIN_DIR)
        return
    # Built next to its final place and renamed only when complete: a failure never leaves a
    # half vault that the next run would take for an existing one.
    staging = BRAIN_DIR + ".tmp-" + STAMP
    shutil.copytree(os.path.join(REPO, "vault-template"), staging)
    # Written to the vault's OWN config, so every later commit (brain_sync, at each session
    # end) works too: a global commit.gpgsign must not stop a local-only vault, and a
    # notebook without a global git identity must still be able to commit to it.
    local_config = [("commit.gpgsign", "false")]
    _, name = git(staging, "config", "user.name")
    _, email = git(staging, "config", "user.email")
    if not (name and email):
        local_config += list(VAULT_IDENTITY)
    for args in (
        ["init", "-q"],
        ["symbolic-ref", "HEAD", "refs/heads/main"],
        *(["config", key, value] for key, value in local_config),
        ["add", "-A"],
        ["commit", "-q", "--no-verify", "-m", "chore: start the work vault"],
    ):
        rc, _ = git(staging, *args)
        if rc != 0:
            shutil.rmtree(staging, ignore_errors=True)
            raise SetupError(
                "git %s falhou ao criar o vault; nada foi deixado em %s" % (args[0], BRAIN_DIR)
            )
    try:
        os.rename(staging, BRAIN_DIR)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise SetupError("não consegui criar o vault em %s (%s)" % (BRAIN_DIR, exc)) from exc
    say("vault: criado em %s (git local, sem remote)" % BRAIN_DIR)


# ------------------------------------------------------------------ main


def parse(argv):
    parser = argparse.ArgumentParser(
        description="Instala o fluxo do Obsidian, as skills brainstorming e writing-plans e a "
        "status line em ~/.claude."
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="mostra o que faria, sem escrever nada"
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        user, manifest = preflight()
    except SetupError as exc:
        say("ERRO: %s" % exc)
        return 2
    dry = args.dry_run
    say("instalando %s em %s%s" % (REPO, CLAUDE_DIR, " (dry-run)" if dry else ""))
    previous = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
    files, installed, counts, skipped, theirs = install_skills(previous, dry)
    counts["removidos"] = remove_dropped(files, previous, dry, theirs)
    if not dry:
        # Now, not at the end: if a later step fails, the next run still knows these copies
        # are ours (without the manifest it would take them for someone else's and skip them).
        write_json(MANIFEST, {"repo": REPO, "files": installed}, dry)
    say("skills copiadas: " + ", ".join("%d %s" % (n, k) for k, n in counts.items()))
    failures = []
    if run_script("link_sync_stack.py", dry=dry):
        failures.append("links do fluxo do Obsidian (veja acima)")
    links_ready = dry or (os.path.isfile(STATUS_SCRIPT) and os.path.isfile(HOOK_SCRIPT))
    cfg, notes, not_configured = configured(user, links_ready)
    failures.extend(not_configured)
    if write_json(SETTINGS, cfg, dry, backup_old=True):
        say("settings.json: atualizado")
    try:
        ensure_vault(dry)
    except SetupError as exc:
        failures.append(str(exc))
    for note in notes:
        say("AVISO: " + note)
    if skipped:
        say("AVISO: skills puladas, intactas: %s (veja acima por quê)" % ", ".join(skipped))
    say(NEXT_STEPS)
    if failures:
        say("TERMINOU COM PROBLEMAS: " + "; ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        _reconf = getattr(_stream, "reconfigure", None)
        if _reconf is not None:
            try:
                _reconf(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    sys.exit(main())
