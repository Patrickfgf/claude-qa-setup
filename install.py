#!/usr/bin/env python3
"""install.py — install this Claude Code setup into ~/.claude and create the work vault.

In order, and only after every check passed (nothing is written before that):
  1. copies skills/, agents/, commands/, rules/ and config/CLAUDE.md into ~/.claude, plus
     the optional packs chosen with --with. A file you edited there, or one that was there
     before, goes to ~/.claude/backups/install-<stamp>/ before it is replaced; a file this
     installer put there and the repo no longer has is removed.
  2. links ~/.claude/scripts, skills/resume and skills/end-session INTO this repo
     (scripts/link_sync_stack.py): the brain stack runs from the checkout, so a `git pull`
     here updates it.
  3. merges config/settings.base.json into ~/.claude/settings.json (your values win, lists
     are joined), sets env.BRAIN_SETUP_DIR to this repo and adds the secret_guard
     PreToolUse hook; then adds the SessionEnd hook (scripts/install_session_end_hook.py).
  4. creates ~/obsidian-brain as a LOCAL git repo with no remote. An existing vault is never
     changed; if it has a remote, you are warned.

The vendored items are copies, not links, so nothing changed in ~/.claude flows back into
this public repo by accident. Only the brain stack is linked.

Usage:  python install.py [--with PACK[,PACK...] | --with none] [--dry-run] [--force]
        (on Windows: py -3 install.py). Packs are the folders of optional/. Without --with,
        the packs of the previous install are kept. --force is passed to the linker.
Env overrides (for testing): CLAUDE_DIR, BRAIN_DIR.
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
HOME = os.path.expanduser("~")
CLAUDE_DIR = os.environ.get("CLAUDE_DIR") or os.path.join(HOME, ".claude")
BRAIN_DIR = os.environ.get("BRAIN_DIR") or os.path.join(HOME, "obsidian-brain")
SETTINGS = os.path.join(CLAUDE_DIR, "settings.json")
MANIFEST = os.path.join(CLAUDE_DIR, ".claude-qa-setup.json")
BASE_SETTINGS = os.path.join(REPO, "config", "settings.base.json")
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
BACKUP_DIR = os.path.join(CLAUDE_DIR, "backups", "install-" + STAMP)
GUARD = os.path.join(CLAUDE_DIR, "scripts", "secret_guard.py")
COPIED = ("skills", "agents", "commands", "rules")
LINKED = ("skills/resume", "skills/end-session")  # installed by link_sync_stack.py
SKIPPED_DIRS = {"__pycache__", ".pytest_cache"}
VAULT_IDENTITY = ["-c", "user.name=obsidian-brain", "-c", "user.email=brain@localhost"]
NEXT_STEPS = """
Próximos passos (opcionais; confirme antes com a TI o que a empresa permite):
  - Reinicie o Claude Code para carregar skills, agents, rules e hooks.
  - MCP DuckDB, para consultar CSV/Parquet local com SQL (precisa do uv):
      claude mcp add --scope user duckdb -- uvx --python 3.12 mcp-server-motherduck --db-path :memory: --read-write
  - Plugins (comando /plugin): veja a seção "Plugins" do README.
"""


class SetupError(Exception):
    pass


def say(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ checks (no writes)


def packs_available():
    root = os.path.join(REPO, "optional")
    return (
        sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
        if os.path.isdir(root)
        else []
    )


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


def choose_packs(option, manifest):
    available = packs_available()
    if option is None:
        kept = [p for p in manifest.get("packs", []) if p in available]
        return kept
    chosen = [p.strip() for word in option for p in word.split(",") if p.strip()]
    if [p.lower() for p in chosen] == ["none"]:
        return []
    unknown = [p for p in chosen if p not in available]
    if unknown:
        raise SetupError(
            "pack desconhecido: %s. Disponíveis: %s" % (", ".join(unknown), ", ".join(available))
        )
    return chosen


def preflight(args):
    """Everything that can fail before a write: (packs, base settings, user settings, manifest)."""
    if sys.version_info < (3, 8):
        raise SetupError("precisa de Python 3.8 ou mais novo")
    if shutil.which("git") is None:
        raise SetupError("git não encontrado no PATH")
    base = read_json(BASE_SETTINGS, "config/settings.base.json") or {}
    user = read_json(SETTINGS, "settings.json")
    user = {} if user is None else user
    if not isinstance(user, dict) or not isinstance(base, dict):
        raise SetupError(
            "%s precisa ser um objeto JSON ({...}). Corrija e rode de novo." % SETTINGS
        )
    try:
        manifest = read_json(MANIFEST, "manifesto do instalador") or {}
    except SetupError as exc:
        say("AVISO: %s Sigo como instalação nova." % exc)
        manifest = {}
    return choose_packs(args.with_packs, manifest), base, user, manifest


# ------------------------------------------------------------------ 1. copied items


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


def wanted(packs):
    files = {}
    for base in [REPO] + [os.path.join(REPO, "optional", p) for p in packs]:
        for top in COPIED:
            for rel, src in walk(os.path.join(base, top), top).items():
                if not any(rel.startswith(link + "/") for link in LINKED):
                    files[rel] = src
    files["CLAUDE.md"] = os.path.join(REPO, "config", "CLAUDE.md")
    return files


def sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dest_of(rel):
    return os.path.join(CLAUDE_DIR, *rel.split("/"))


def inside_claude_dir(dest):
    """False when dest would land outside ~/.claude, e.g. through the junction of a linked skill."""
    root = os.path.realpath(CLAUDE_DIR)
    parent = os.path.realpath(os.path.dirname(dest))
    return parent == root or parent.startswith(root + os.sep)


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


def remove_dropped(files, previous, dry):
    """Remove what a previous install put here and is no longer wanted; returns the count."""
    removed = 0
    for rel in sorted(set(previous) - set(files)):
        dest = dest_of(rel)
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


def merge(ours, theirs):
    """theirs is the user's settings: their scalars win, lists are joined, dicts merge."""
    if isinstance(ours, dict) and isinstance(theirs, dict):
        return {**ours, **{k: merge(ours[k], v) if k in ours else v for k, v in theirs.items()}}
    if isinstance(ours, list) and isinstance(theirs, list):
        return theirs + [x for x in ours if x not in theirs]
    return theirs


def interpreter_is_gone(command):
    """Same rule as install_session_end_hook.py: an absolute interpreter path that vanished."""
    command = command.strip()
    exe = command[1:].split('"', 1)[0] if command.startswith('"') else command.split(" ", 1)[0]
    return os.path.isabs(exe) and not os.path.isfile(exe)


def with_guard_and_setup_dir(cfg, add_guard=True):
    """A copy of cfg pointing env.BRAIN_SETUP_DIR here, with the secret_guard hook added once.
    add_guard=False when the guard script is missing: `python missing.py` exits 2, which a
    PreToolUse hook reads as BLOCK, so the hook would stop every Bash command."""
    cfg = json.loads(json.dumps(cfg))
    cfg.setdefault("env", {})["BRAIN_SETUP_DIR"] = REPO
    if not add_guard:
        return cfg
    command = '"%s" "%s"' % (sys.executable, GUARD)
    groups = cfg.setdefault("hooks", {}).setdefault("PreToolUse", [])
    for group in groups:
        for hook in group.get("hooks") or []:
            if "secret_guard.py" in (hook.get("command") or ""):
                if interpreter_is_gone(hook["command"]):
                    hook["command"] = command
                return cfg
    groups.append(
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 30}]}
    )
    return cfg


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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)  # atomic: a crash mid-write never leaves half a file
    return True


# ------------------------------------------------------------------ 4. vault


def git(cwd, *args):
    out = subprocess.run(
        ["git", "-C", cwd, *args], capture_output=True, text=True, encoding="utf-8"
    )
    return out.returncode, out.stdout.strip()


def ensure_vault(dry):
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
                "AVISO: o vault %s tem remote (%s). Este setup assume vault só local, para dados da "
                "empresa não saírem da máquina. Não mexi nele."
                % (BRAIN_DIR, remotes.replace("\n", ", "))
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
    _, email = git(staging, "config", "user.email")
    identity = [] if email else VAULT_IDENTITY
    for args in (
        ["init", "-q"],
        ["symbolic-ref", "HEAD", "refs/heads/main"],
        ["add", "-A"],
        # A global commit.gpgsign or a pre-commit hook must not stop a local-only vault.
        [
            *identity,
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "--no-verify",
            "-m",
            "chore: start the work vault",
        ],
    ):
        rc, _ = git(staging, *args)
        if rc != 0:
            shutil.rmtree(staging, ignore_errors=True)
            raise SetupError(
                "git %s falhou ao criar o vault; nada foi deixado em %s" % (args[-1], BRAIN_DIR)
            )
    os.rename(staging, BRAIN_DIR)
    say("vault: criado em %s (git local, sem remote)" % BRAIN_DIR)


# ------------------------------------------------------------------ main


def parse(argv):
    parser = argparse.ArgumentParser(description="Instala este setup do Claude Code em ~/.claude.")
    parser.add_argument(
        "--with",
        dest="with_packs",
        nargs="+",  # PowerShell 5.1 splits an unquoted `jira,docker` into two arguments
        metavar="PACK",
        help="packs opcionais, separados por vírgula (ou 'none'): " + ", ".join(packs_available()),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="mostra o que faria, sem escrever nada"
    )
    parser.add_argument("--force", action="store_true", help="repassado ao link_sync_stack.py")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse(argv)
    try:
        packs, base, user, manifest = preflight(args)
    except SetupError as exc:
        say("ERRO: %s" % exc)
        return 2
    dry = args.dry_run
    say(
        "instalando %s em %s%s; packs: %s"
        % (REPO, CLAUDE_DIR, " (dry-run)" if dry else "", ", ".join(packs) or "nenhum")
    )
    files = wanted(packs)
    installed, counts = copy_files(files, manifest.get("files", {}), dry)
    counts["removidos"] = remove_dropped(files, manifest.get("files", {}), dry)
    say("itens: " + ", ".join("%d %s" % (n, k) for k, n in counts.items()))
    failures = []
    if run_script("link_sync_stack.py", *(["--force"] if args.force else []), dry=dry):
        failures.append(
            "links do brain (veja acima; --force move as cópias divergentes para backup)"
        )
    guard_ready = dry or os.path.isfile(GUARD)
    if not guard_ready:
        failures.append(
            "hook secret_guard NÃO instalado (%s não existe porque os links falharam)" % GUARD
        )
    if write_json(
        SETTINGS, with_guard_and_setup_dir(merge(base, user), guard_ready), dry, backup_old=True
    ):
        say("settings.json: atualizado")
    if run_script("install_session_end_hook.py", dry=dry):
        failures.append("hook SessionEnd")
    try:
        ensure_vault(dry)
    except SetupError as exc:
        failures.append(str(exc))
    if not dry:
        write_json(MANIFEST, {"repo": REPO, "packs": packs, "files": installed}, dry)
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
