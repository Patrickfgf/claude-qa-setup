"""brain_sync.py against two simulated PCs: a bare remote and two clones of the vault.

Each scenario replays a real incident from the vault's history (2026-08-05 .. 2026-09-25)
or a failure mode the procedure must survive. The vault's own merge rules are copied in
(GITATTRIBUTES) so the daily-log `union` driver behaves as in production.

Run: uv run --with pytest pytest tests/
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "scripts" / "brain_sync.py"
BRIDGE_V5 = ROOT / "scripts" / "memory_bridge.py"
BRIDGE_V4 = ROOT / "tests" / "fixtures" / "memory_bridge_v4.py"

# Same rules as ~/obsidian-brain/.gitattributes (the lines that matter for merging).
GITATTRIBUTES = (
    "* text=auto eol=lf\nlogs/*/[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*.md merge=union\n"
)
TODAY = "2026-09-25"


def git(cwd, *args, check=True):
    p = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8"
    )
    if check and p.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), p.stdout + p.stderr))
    return p.stdout.strip()


def clone(remote, dst, host):
    git(dst.parent, "clone", "-q", str(remote), dst.name)
    git(dst, "config", "user.name", host)
    git(dst, "config", "user.email", host.lower() + "@example.com")
    return dst


@pytest.fixture
def world(tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = clone(remote, tmp_path / "seed", "SEED")
    (seed / ".gitattributes").write_text(GITATTRIBUTES, encoding="utf-8")
    (seed / "logs" / "p").mkdir(parents=True)
    (seed / "logs" / "p" / "_open-todos.md").write_text(
        "# TODOs\n\n- [ ] A\n- [ ] B\n", encoding="utf-8"
    )
    (seed / "claude-memory").mkdir()
    (seed / "claude-memory" / ".keep").write_text("", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "origin", "main")
    a = clone(remote, tmp_path / "pc-a", "MAC")
    b = clone(remote, tmp_path / "pc-b", "WINPC")
    return SimpleNamespace(tmp=tmp_path, remote=remote, a=a, b=b)


def sync(vault, *args, host=None, **env):
    # CLAUDE_DIR: brain_sync exports Claude's memory on every sync; never read the real ~/.claude.
    e = dict(
        os.environ,
        BRAIN_DIR=str(vault),
        BRIDGE_HOST=host or vault.name.upper(),
        CLAUDE_DIR=str(vault.parent / ("claude-" + vault.name)),
        BRAIN_SYNC_LOCK_WAIT="1",
        BRAIN_SYNC_TIMEOUT="20",
        BRAIN_SYNC_LOG=str(vault.parent / "bg.log"),
    )
    e.pop("BRAIN_LOCAL_ONLY", None)  # set in a work-notebook session; a test opts in itself
    e.update(env)
    p = subprocess.run(
        [sys.executable, str(SYNC), "sync", *args],
        env=e,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert p.returncode == 0, "brain_sync must never fail its caller"
    return p.stdout


def clean(vault):
    return (
        git(vault, "status", "--porcelain") == "" and not (vault / ".git" / "rebase-merge").exists()
    )


def write(vault, rel, text, append=False):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a" if append else "w", encoding="utf-8") as fh:
        fh.write(text)


def last_outcome(vault):
    return json.loads((vault / ".git" / "brain-sync-last.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ incidents replayed


def test_control_legacy_resume_fails_on_this_morning_scenario(world):
    """The old /resume (pull --rebase --autostash) against an untracked auto-log that the
    other PC also created and pushed: git refuses the pull. This is the 2026-09-25 failure."""
    write(world.b, "logs/p/%s.md" % TODAY, "## log rico do outro PC\n")
    assert "publicado" in sync(world.b)
    write(world.a, "logs/p/%s.md" % TODAY, "## Sessao encerrada (auto-log 10:15)\n")

    p = subprocess.run(
        ["git", "-C", str(world.a), "pull", "--rebase", "--autostash", "-q", "origin", "main"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert p.returncode != 0 and "untracked working tree files would be overwritten" in p.stderr


def test_untracked_autolog_vs_same_file_from_the_other_pc_merges(world):
    write(world.b, "logs/p/%s.md" % TODAY, "## log rico do outro PC\n")
    sync(world.b)
    write(world.a, "logs/p/%s.md" % TODAY, "## Sessao encerrada (auto-log 10:15)\n")

    out = sync(world.a)

    assert "publicado" in out and clean(world.a)
    text = (world.a / "logs" / "p" / ("%s.md" % TODAY)).read_text(encoding="utf-8")
    assert "log rico do outro PC" in text and "auto-log 10:15" in text


def test_both_pcs_append_autologs_to_the_same_day_offline_then_sync(world):
    base = "logs/p/%s.md" % TODAY
    write(world.a, base, "# Session\n")
    sync(world.a)
    sync(world.b)
    write(world.a, base, "## auto-log A 10:00\n", append=True)
    write(world.b, base, "## auto-log B 10:05\n", append=True)

    out_a, out_b = sync(world.a), sync(world.b)
    sync(world.a)

    assert "publicado" in out_a and "publicado" in out_b
    for vault in (world.a, world.b):
        text = (vault / base).read_text(encoding="utf-8")
        assert "auto-log A 10:00" in text and "auto-log B 10:05" in text and "<<<<<<<" not in text
        assert clean(vault)


def test_real_conflict_on_open_todos_aborts_cleanly_and_keeps_local_work(world):
    todos = "logs/p/_open-todos.md"
    write(world.a, todos, "# TODOs\n\n- [ ] A\n- [x] B\n")
    write(world.b, todos, "# TODOs\n\n- [ ] A\n- [ ] B (reescrito no outro PC)\n")
    sync(world.a)
    remote_head = git(world.remote, "rev-parse", "main")

    out = sync(world.b)

    assert "CONFLITO" in out and "_open-todos.md" in out
    assert clean(world.b), "the repo must not be left mid-rebase"
    assert "reescrito no outro PC" in git(world.b, "log", "-p", "-1")
    assert git(world.remote, "rev-parse", "main") == remote_head
    assert last_outcome(world.b)["outcome"] == "conflict"


def make_claude(world, host):
    """A Claude config dir with one project that has memory, as that PC would have."""
    claude = world.tmp / ("claude-" + host)
    slug = claude / "projects" / ("-slug-" + host)
    (slug / "memory").mkdir(parents=True, exist_ok=True)
    repo = world.tmp / ("repo-" + host)
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".brain-project").write_text("proj-" + host + "\n", encoding="utf-8")
    (slug / "s.jsonl").write_text(json.dumps({"cwd": str(repo)}) + "\n", encoding="utf-8")
    return claude


def run_bridges(world, plan, rounds=3):
    """Each round, every PC edits its memory, runs import + export, then syncs."""
    outs = []
    for round_ in range(rounds):
        for host, vault, bridge in plan:
            claude = make_claude(world, host)
            (claude / "projects" / ("-slug-" + host) / "memory" / "m.md").write_text(
                "round %d\n" % round_
            )
            env = dict(os.environ, CLAUDE_DIR=str(claude), BRAIN_DIR=str(vault), BRIDGE_HOST=host)
            for cmd in (["import", "--legacy"], ["export"]):  # v4 ignores the extra argument
                subprocess.run(
                    [sys.executable, str(bridge), *cmd], env=env, check=True, capture_output=True
                )
            outs.append(sync(vault, host=host))
        time.sleep(1.1)  # v4 stamps whole seconds: make every v4 run rewrite its timestamps
    return outs


def test_two_pcs_running_the_v5_bridge_and_sync_never_conflict(world):
    """The six manifest incidents: both PCs export/import between syncs."""
    outs = run_bridges(world, [("MAC", world.a, BRIDGE_V5), ("WINPC", world.b, BRIDGE_V5)])

    assert all("publicado" in o for o in outs), outs
    assert not (world.a / "claude-memory" / "manifest.json").exists()
    assert sorted(p.name for p in (world.a / "claude-memory" / "_hosts").iterdir()) == [
        "MAC.json",
        "WINPC.json",
    ]


def test_control_two_v4_pcs_do_conflict_on_the_manifest(world):
    """Control: the same rounds with the old bridge on both PCs reproduce the incident."""
    outs = run_bridges(world, [("MAC", world.a, BRIDGE_V4), ("WINPC", world.b, BRIDGE_V4)])

    assert any("CONFLITO" in o and "manifest.json" in o for o in outs), outs


def test_a_v4_pc_still_writing_the_legacy_manifest_does_not_conflict_with_a_v5_pc(world):
    """Transition period: the Windows PC is not updated yet and keeps rewriting manifest.json."""
    outs = run_bridges(world, [("MAC", world.a, BRIDGE_V5), ("WINPC", world.b, BRIDGE_V4)])

    assert all("publicado" in o for o in outs), outs
    assert (world.a / "claude-memory" / "manifest.json").exists(), "kept while WINPC is on v4"


# ------------------------------------------------------------------ failure modes


def test_offline_keeps_the_local_commit_and_exits_zero(world):
    git(world.a, "remote", "set-url", "origin", str(world.tmp / "nowhere.git"))
    write(world.a, "notes/n.md", "nota\n")

    out = sync(world.a)

    assert "offline" in out and "fatal:" in out, (
        "the message must name the git error, not its trailing advice"
    )
    assert clean(world.a) and "chore(vault)" in git(world.a, "log", "-1", "--format=%s")
    assert last_outcome(world.a)["outcome"] == "offline"


def test_a_held_lock_skips_without_touching_anything(world):
    (world.a / ".git" / "brain-sync.lock").write_text(
        "%d now\n" % os.getpid(), encoding="utf-8"
    )  # alive
    write(world.a, "notes/n.md", "nota\n")

    out = sync(world.a)

    assert "outro sync em andamento" in out
    assert git(world.a, "status", "--porcelain") == "?? notes/"


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


@pytest.mark.skipif(os.name == "nt", reason="POSIX pid/sh mechanics")
def test_a_lock_from_a_dead_process_is_taken_over_at_once(world):
    lock = world.a / ".git" / "brain-sync.lock"
    lock.write_text("%d just now\n" % dead_pid(), encoding="utf-8")  # fresh mtime, owner gone
    write(world.a, "notes/n.md", "nota\n")

    assert "publicado" in sync(world.a)
    assert not lock.exists()


def test_a_repo_left_mid_rebase_is_refused_not_touched(world):
    (world.a / ".git" / "rebase-merge").mkdir()
    write(world.a, "notes/n.md", "nota\n")

    out = sync(world.a)

    assert "RECUSADO" in out
    assert git(world.a, "status", "--porcelain") == "?? notes/"


def test_end_session_commits_the_project_logs_apart_from_the_rest(world):
    write(world.a, "logs/p/%s.md" % TODAY, "## Feito hoje\n")
    write(world.a, "notes/n.md", "nota\n")

    sync(world.a, "--project", "p", "--date", TODAY)

    subjects = git(world.a, "log", "-2", "--format=%s").splitlines()
    assert subjects == ["chore(vault): sync de PC-A", "log(p): %s" % TODAY]
    assert git(world.a, "show", "--name-only", "--format=", "HEAD~1") == "logs/p/%s.md" % TODAY


def test_a_failed_background_run_is_reported_by_the_next_foreground_run(world):
    url = git(world.a, "remote", "get-url", "origin")
    git(world.a, "remote", "set-url", "origin", str(world.tmp / "nowhere.git"))
    write(world.a, "notes/n.md", "nota\n")
    sync(world.a, "--background")
    git(world.a, "remote", "set-url", "origin", url)

    out = sync(world.a)

    assert "AVISO: o sync em segundo plano" in out and "offline" in out
    assert "publicado" in out


def test_sync_bg_detaches_and_publishes(world):
    write(world.a, "logs/p/%s.md" % TODAY, "## auto-log\n")
    env = dict(
        os.environ,
        BRAIN_DIR=str(world.a),
        BRIDGE_HOST="MAC",
        BRAIN_SYNC_LOG=str(world.tmp / "bg.log"),
    )

    started = time.time()
    subprocess.run([sys.executable, str(SYNC), "sync-bg", "--project", "p"], env=env, check=True)
    returned_after = time.time() - started
    for _ in range(100):
        status = world.a / ".git" / "brain-sync-last.json"
        if status.exists():
            break
        time.sleep(0.1)

    assert status.exists(), "background sync never finished (see bg.log)"
    assert returned_after < 2, "the hook must not wait for the network"
    assert last_outcome(world.a)["outcome"] == "ok"
    # log(p) is not necessarily last: the memory export may add a chore(vault) commit after it.
    assert (
        "log(p): %s" % time.strftime("%Y-%m-%d")
        in git(world.remote, "log", "-3", "--format=%s", "main").splitlines()
    )


def test_a_failing_commit_is_reported_and_nothing_is_pushed(world):
    git(world.a, "config", "user.useConfigOnly", "true")
    git(world.a, "config", "--unset", "user.name")
    git(world.a, "config", "--unset", "user.email")
    write(world.a, "notes/n.md", "nota\n")
    remote_head = git(world.remote, "rev-parse", "main")

    out = sync(
        world.a,
        HOME=str(world.tmp),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        EMAIL="",
        GIT_AUTHOR_NAME="",
        GIT_COMMITTER_NAME="",
    )

    assert "ERRO" in out and "commitar" in out
    assert git(world.remote, "rev-parse", "main") == remote_head


def test_a_detached_head_is_refused_before_anything_is_committed(world):
    """Review finding: committing first stranded the commit on the `git checkout main` the refusal recommends."""
    git(world.a, "checkout", "-q", "--detach")
    head = git(world.a, "rev-parse", "HEAD")
    write(world.a, "logs/p/%s.md" % TODAY, "## trabalho real\n")

    out = sync(world.a, "--project", "p")

    assert "RECUSADO" in out and "HEAD destacado" in out
    assert git(world.a, "rev-parse", "HEAD") == head
    assert git(world.a, "status", "--porcelain") == "?? logs/p/%s.md" % TODAY


def test_session_end_hook_writes_the_autolog_and_it_reaches_the_remote(world):
    """End to end: the SessionEnd hook of a work session, with the vault at ~/obsidian-brain."""
    home = world.tmp / "home"
    home.mkdir()
    vault = clone(world.remote, home / "obsidian-brain", "MAC")
    repo = world.tmp / "work-repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".brain-project").write_text("p\n", encoding="utf-8")
    hook = ROOT / "scripts" / "session_end_log.py"
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), BRIDGE_HOST="MAC")

    started = time.time()
    subprocess.run(
        [sys.executable, str(hook)],
        input=json.dumps({"cwd": str(repo), "reason": "exit"}),
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    returned_after = time.time() - started
    for _ in range(100):
        if (vault / ".git" / "brain-sync-last.json").exists():
            break
        time.sleep(0.1)

    assert (vault / ".git" / "brain-sync-last.json").exists(), "background sync never finished"
    assert returned_after < 3, "session shutdown must not wait for the sync"
    assert last_outcome(vault)["outcome"] == "ok"
    today = time.strftime("%Y-%m-%d")
    assert git(world.remote, "log", "-1", "--format=%s", "main") == "log(p): %s" % today
    assert "auto-log" in git(world.remote, "show", "main:logs/p/%s.md" % today)


# ------------------------------------------------------------------ review findings (2026-09-25)


def test_a_stray_index_lock_is_refused_before_anything_is_committed(world):
    """Review finding: `git add` failed on the lock, "nothing staged" read as "nothing to do", and it said published."""
    (world.a / ".git" / "index.lock").write_text("", encoding="utf-8")
    write(world.a, "logs/p/%s.md" % TODAY, "## trabalho real\n")
    head = git(world.a, "rev-parse", "HEAD")

    out = sync(world.a, "--project", "p")

    assert "RECUSADO" in out and "index.lock" in out and "publicado" not in out
    assert git(world.a, "rev-parse", "HEAD") == head


@pytest.mark.skipif(os.name == "nt", reason="POSIX pid/sh mechanics")
def test_a_fetch_timeout_is_offline_and_leaves_no_rebase_behind(world):
    hang = world.tmp / "hanging-ssh"
    hang.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    hang.chmod(0o755)
    git(world.a, "remote", "set-url", "origin", "ssh://unreachable.invalid/vault.git")
    write(world.a, "notes/n.md", "nota\n")

    out = sync(world.a, BRAIN_SYNC_TIMEOUT="2", GIT_SSH_COMMAND=str(hang))

    assert "offline" in out and "timeout" in out
    assert clean(world.a) and "chore(vault)" in git(world.a, "log", "-1", "--format=%s")


def test_a_slow_merge_during_the_rebase_is_not_killed_midway(world):
    """Review finding: a rebase killed by the network timeout left rebase-merge/ and index.lock behind."""
    for vault in (world.a, world.b):
        write(vault, ".gitattributes", GITATTRIBUTES + "f.md merge=slow\n")
    sync(world.a)
    sync(world.b)
    git(world.b, "config", "merge.slow.driver", "sleep 3; exit 1")
    write(world.a, "f.md", "versão A\n")
    sync(world.a)
    write(world.b, "f.md", "versão B\n")

    out = sync(world.b, BRAIN_SYNC_TIMEOUT="2")

    assert "CONFLITO" in out and "f.md" in out
    assert clean(world.b) and not (world.b / ".git" / "index.lock").exists()
    assert "versão B" in git(world.b, "log", "-p", "-1")


@pytest.mark.skipif(os.name == "nt", reason="POSIX pid/sh mechanics")
def test_a_live_lock_owner_is_not_robbed_even_when_the_lock_is_old(world):
    lock = world.a / ".git" / "brain-sync.lock"
    lock.write_text("%d long ago\n" % os.getpid(), encoding="utf-8")  # this test process: alive
    old = time.time() - 3600
    os.utime(lock, (old, old))

    out = sync(world.a)

    assert "outro sync em andamento" in out and lock.exists()


def test_a_push_the_remote_refuses_on_purpose_is_blocked_not_offline(world):
    hook = world.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'GH001: Large files detected' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    write(world.a, "notes/n.md", "nota\n")

    out = sync(world.a)

    assert "BLOQUEADO" in out and "offline" not in out
    assert last_outcome(world.a)["outcome"] == "blocked"


def test_project_logs_hidden_by_gitignore_are_reported(world):
    write(world.a, ".gitignore", "*.log\n")
    sync(world.a)
    write(world.a, "logs/p/sessao.log", "conteúdo\n")

    out = sync(world.a, "--project", "p")

    assert "AVISO" in out and "logs/p/sessao.log" in out


def test_a_lock_older_than_six_hours_is_taken_over_even_if_its_pid_answers(world):
    """After a reboot the pid in an orphan lock may belong to an unrelated process."""
    lock = world.a / ".git" / "brain-sync.lock"
    lock.write_text("%d before the reboot\n" % os.getpid(), encoding="utf-8")
    old = time.time() - 7 * 3600
    os.utime(lock, (old, old))

    assert "publicado" in sync(world.a)


def test_control_windows_python_mangles_a_utf8_stdin(tmp_path):
    """Root cause: Windows Python decodes a piped stdin with cp1252; Claude Code sends UTF-8."""
    payload = json.dumps({"cwd": "C:\\Users\\user\\Documents\\Projeto_Café"}, ensure_ascii=False)
    p = subprocess.run(
        [sys.executable, "-c", "import json,sys; print(json.load(sys.stdin)['cwd'])"],
        input=payload.encode("utf-8"),
        capture_output=True,
        env=dict(os.environ, PYTHONIOENCODING="cp1252"),
    )

    assert "Café" not in p.stdout.decode("cp1252")


def test_the_hook_reads_an_accented_cwd_even_with_a_cp1252_stdin(world):
    home = world.tmp / "home"
    home.mkdir()
    clone(world.remote, home / "obsidian-brain", "MAC")
    repo = world.tmp / "Projeto_Café"
    (repo / ".git").mkdir(parents=True)
    hook = ROOT / "scripts" / "session_end_log.py"
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        PYTHONIOENCODING="cp1252",
        BRAIN_SYNC_DISABLE="1",
    )

    subprocess.run(
        [sys.executable, str(hook)],
        env=env,
        check=True,
        input=json.dumps({"cwd": str(repo), "reason": "exit"}, ensure_ascii=False).encode("utf-8"),
    )

    assert (
        home / "obsidian-brain" / "logs" / "Projeto_Café" / (time.strftime("%Y-%m-%d") + ".md")
    ).exists()


def test_a_crlf_warning_on_stderr_is_not_read_as_a_conflicted_file(world):
    """First run on Windows (2026-09-26): core.autocrlf=true makes git print "CRLF will be
    replaced by LF" on stderr, and preflight read that line as one more conflicted file, so
    every sync was refused. Forced here with explicit CRLF bytes, so it fails on any OS."""
    write(world.a, "f.md", "linha\n")
    sync(world.a)
    sync(world.b)
    git(world.b, "config", "core.autocrlf", "true")
    git(world.b, "config", "core.safecrlf", "warn")
    (world.b / "f.md").write_bytes(b"linha\r\nnova\r\n")

    out = sync(world.b)

    assert "publicado" in out and "RECUSADO" not in out, out
    assert clean(world.b)


# ------------------------------------------------------------------ second Windows audit (2026-09-26)


def load_brain_sync(vault):
    import importlib.util

    spec = importlib.util.spec_from_file_location("brain_sync_under_test", SYNC)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.BRAIN_DIR = str(vault)
    return mod


GRANDCHILD_HOLDS_THE_PIPE = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],\n"
    "                 stdout=sys.stdout, stderr=sys.stderr, close_fds=False)\n"
    "time.sleep(30)\n"
)


def test_a_timeout_returns_even_when_a_grandchild_holds_the_output_pipe(world):
    """Windows: subprocess.run kills git.exe on timeout, then waits for EOF on the pipes,
    which git-remote-https.exe (a grandchild) still holds. The sync hung past the 5-min
    lock age and a second sync took the lock over. The whole tree must die."""
    bs = load_brain_sync(world.a)
    started = time.time()

    rc, out = bs._run([sys.executable, "-c", GRANDCHILD_HOLDS_THE_PIPE], timeout=2)

    assert rc == 124 and "timeout" in out
    assert time.time() - started < 15


def test_releasing_a_lock_another_process_took_over_leaves_it_alone(world):
    bs = load_brain_sync(world.a)
    lock = bs.acquire_lock()
    Path(lock).write_text("999999 2026-09-26T13:00:00\n", encoding="utf-8")  # taken over meanwhile

    bs.release_lock(lock)

    assert Path(lock).exists()
    Path(lock).unlink()


def test_a_conflict_on_an_accented_path_names_the_file_readably(world):
    todos = "logs/Projeto_Café/_open-todos.md"
    write(world.a, todos, "- [ ] A\n")
    sync(world.a)
    sync(world.b)
    write(world.a, todos, "- [x] A\n")
    write(world.b, todos, "- [ ] A (outro PC)\n")
    sync(world.a)

    out = sync(world.b)

    assert "CONFLITO" in out and "logs/Projeto_Café/_open-todos.md" in out, out
    assert "\303" not in out


def test_an_ignored_local_file_the_other_pc_starts_tracking_is_not_overwritten(world):
    """git treats ignored files as expendable: the rebase replaced a local ignored file
    with the other PC's version of the same path, and the sync said 'publicado'."""
    for vault in (world.a, world.b):
        write(vault, ".gitignore", "logs/rascunhos/\n")
    sync(world.a)
    sync(world.b)
    write(world.b, "logs/rascunhos/2026-09-26.md", "rascunho só deste PC\n")
    write(world.a, "logs/rascunhos/2026-09-26.md", "versão do outro PC\n")
    git(world.a, "add", "-f", "logs/rascunhos/2026-09-26.md")
    git(world.a, "commit", "-q", "-m", "track it")
    git(world.a, "push", "-q", "origin", "main")

    out = sync(world.b)

    assert "rascunhos/2026-09-26.md" in out and "publicado" not in out, out
    assert (world.b / "logs/rascunhos/2026-09-26.md").read_text(
        encoding="utf-8"
    ) == "rascunho só deste PC\n"
    assert clean(world.b)


def claude_with_memory(world, vault, text):
    """The Claude config of the PC that owns `vault`: one project 'shared' with one memory note."""
    claude = vault.parent / ("claude-" + vault.name)
    repo = world.tmp / "repo-shared"
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".brain-project").write_text("shared\n", encoding="utf-8")
    slug = claude / "projects" / "-slug-shared"
    (slug / "memory").mkdir(parents=True, exist_ok=True)
    (slug / "s.jsonl").write_text(json.dumps({"cwd": str(repo)}) + "\n", encoding="utf-8")
    note = slug / "memory" / "note.md"
    note.write_text(text, encoding="utf-8")
    return note


def test_a_plain_sync_exports_the_memory_so_the_hook_path_carries_it(world):
    """Before: only /end-session exported memory. Sessions closed without it (the SessionEnd
    hook) left edits in ~/.claude, where the next import could overwrite them."""
    claude_with_memory(world, world.b, "lição aprendida no Windows\n")

    out = sync(world.b)

    assert "publicado" in out, out
    assert "lição aprendida no Windows" in git(
        world.remote, "show", "main:claude-memory/shared/note.md"
    )


def test_memory_edited_on_both_pcs_is_a_visible_conflict_not_a_silent_overwrite(world):
    claude_with_memory(world, world.a, "base\n")
    sync(world.a)
    sync(world.b)
    claude_with_memory(world, world.a, "editado no Mac\n")
    sync(world.a)
    local = claude_with_memory(world, world.b, "editado no Windows\n")

    out = sync(world.b)

    assert "CONFLITO" in out and "claude-memory/shared/note.md" in out, out
    assert local.read_text(encoding="utf-8") == "editado no Windows\n"


# ------------------------------------------------------------------ memory as a link into the vault (2026-10-20)


def slugify(path):
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in str(path))


def linkable_project(world, vault, notes=None, repo_memory=None, name="shared"):
    """A project Claude opened on the PC that owns `vault`, which link_memory can name: a repo
    root with a .brain-project marker, and a slug that slugifies back to it. notes gives the
    slug a real memory folder; repo_memory makes it the old link into the project repo."""
    claude = vault.parent / ("claude-" + vault.name)
    repo = world.tmp / ("repo-%s-%s" % (name, vault.name))
    (repo / ".git").mkdir(parents=True, exist_ok=True)
    (repo / ".brain-project").write_text(name + "\n", encoding="utf-8")
    slug = claude / "projects" / slugify(repo)
    slug.mkdir(parents=True, exist_ok=True)
    (slug / "s.jsonl").write_text(json.dumps({"cwd": str(repo)}) + "\n", encoding="utf-8")
    for folder, files in (
        (slug / "memory", notes),
        (repo / "notes-main" / "memory", repo_memory),
    ):
        for file, text in (files or {}).items():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / file).write_text(text, encoding="utf-8")
    if repo_memory is not None:
        os.symlink(repo / "notes-main" / "memory", slug / "memory", target_is_directory=True)
    return slug


def linked_to(slug, vault, name="shared"):
    return os.path.islink(slug / "memory") and os.path.samefile(
        slug / "memory", vault / "claude-memory" / name
    )


@pytest.mark.skipif(
    os.name == "nt",
    reason="symlinks need Developer Mode on Windows; link_memory's tests cover junctions",
)
def test_a_new_slug_is_linked_into_the_vault_by_the_sync(world):
    slug = linkable_project(world, world.a, notes={"note.md": "nota nova\n"})

    out = sync(world.a)

    assert "publicado" in out, out
    assert linked_to(slug, world.a)
    assert git(world.remote, "show", "main:claude-memory/shared/note.md") == "nota nova"
    assert "memória de shared ligada ao brain" in out, out


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_project_the_sync_cannot_link_is_reported_and_the_rest_still_publishes(world):
    write(world.a, "claude-memory/shared/note.md", "versão do brain\n")
    sync(world.a)
    slug = linkable_project(world, world.a, notes={"note.md": "editada só aqui\n"})
    old = time.time() - 3600
    os.utime(
        slug / "memory" / "note.md", (old, old)
    )  # older than the vault's: the export leaves it too
    write(world.a, "logs/p/x.md", "log\n")

    out = sync(world.a)

    assert "sync: AVISO (memória): RECUSADO shared" in out and "note.md" in out, out
    assert "publicado" in out
    assert not os.path.islink(slug / "memory")


def test_a_note_written_while_the_sync_runs_is_committed_not_a_failed_rebase(world):
    """Memory IS the vault's working tree now: a Claude session can write a note between the
    sync's commit and its rebase, and git refuses to rebase over an unstaged change."""
    write(world.a, "claude-memory/shared/note.md", "v1\n")
    sync(world.a)
    sync(world.b)
    write(world.b, "logs/p/b.md", "do outro PC\n")
    sync(world.b)
    mark = (world.tmp / "hook-ran").as_posix()
    hook = world.a / ".git" / "hooks" / "post-commit"
    hook.write_text(
        "#!/bin/sh\n[ -e '%s' ] && exit 0\ntouch '%s'\n"
        "printf 'escrita no meio do sync\\n' > claude-memory/shared/note.md\n" % (mark, mark),
        encoding="utf-8",
    )
    hook.chmod(0o755)
    write(world.a, "logs/p/a.md", "deste PC\n")

    out = sync(world.a)

    assert "publicado" in out, out
    assert clean(world.a)
    assert (
        git(world.remote, "show", "main:claude-memory/shared/note.md") == "escrita no meio do sync"
    )


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_pc_that_pulled_its_project_repo_before_the_vault_links_without_a_conflict(world):
    """The Windows migration: its memory is still the old link into the project repo, and a
    `git pull` there rewrote a note with a version the Mac published (fresh mtime) while its
    vault is behind. Fetched first, that version is known: no RECUSADO, no export of it over
    the vault, and no CONFLITO against the Mac's later edit of the same line."""
    write(world.a, "claude-memory/shared/MEMORY.md", "- linha 1\n")
    sync(world.a)
    sync(world.b)
    write(world.a, "claude-memory/shared/MEMORY.md", "- linha 1 editada no Mac\n")
    sync(world.a)  # the version that also went into the project repo
    write(world.a, "claude-memory/shared/MEMORY.md", "- linha 1 editada de novo no Mac\n")
    sync(world.a)
    slug = linkable_project(world, world.b, repo_memory={"MEMORY.md": "- linha 1 editada no Mac\n"})
    fresh = time.time() + 60
    os.utime(slug / "memory" / "MEMORY.md", (fresh, fresh))

    out = sync(world.b)

    assert "RECUSADO" not in out and "CONFLITO" not in out and "publicado" in out, out
    assert linked_to(slug, world.b)
    assert (world.b / "claude-memory/shared/MEMORY.md").read_text(
        encoding="utf-8"
    ) == "- linha 1 editada de novo no Mac\n"
    assert clean(world.b)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need Developer Mode on Windows")
def test_a_refused_project_is_not_exported_over_the_vault(world):
    """Review of 2026-10-20: link_memory refused ("nada foi mexido") and the export right
    after copied the local note over the vault's, newest mtime winning, and pushed it."""
    write(world.a, "claude-memory/shared/note.md", "versão do Mac\n")
    sync(world.a)
    sync(world.b)
    slug = linkable_project(world, world.b, notes={"note.md": "cópia velha com data nova\n"})
    fresh = time.time() + 60
    os.utime(slug / "memory" / "note.md", (fresh, fresh))

    out = sync(world.b)

    assert "RECUSADO shared" in out and "publicado" in out, out
    assert git(world.remote, "show", "main:claude-memory/shared/note.md") == "versão do Mac"
    assert (slug / "memory" / "note.md").read_text(
        encoding="utf-8"
    ) == "cópia velha com data nova\n"


def test_a_linker_that_crashes_is_reported_and_nothing_is_exported(world, capsys):
    mod = load_brain_sync(world.a)
    stub = world.tmp / "crashing_linker.py"
    stub.write_text("raise KeyError('boom')\n", encoding="utf-8")
    mod.LINKER = str(stub)

    scope = mod.link_memory()

    assert scope.only == set(), "an empty allowlist: the export copies nothing it cannot vouch for"
    assert "AVISO" in capsys.readouterr().out


def test_the_export_gets_the_skipped_slugs_and_the_refused_projects(world, capsys):
    mod = load_brain_sync(world.a)
    linker = world.tmp / "linker.py"
    linker.write_text(
        "print('RECUSADO Proj One: nada foi mexido neste projeto.')\n"
        "print('   a.md tem 2 versões diferentes: vault | -slug-p')\n"
        "print('ERRO other: não consegui ler a memória (x). Nada foi mexido neste projeto.')\n"
        "print('pulado: -slug-dead (pasta do projeto não encontrada)')\n"
        "print('aplicado: 0 projeto(s) ligado(s), 2 recusado(s)/com erro, 1 slug(s) pulado(s).')\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    bridge = world.tmp / "bridge.py"
    bridge.write_text("import sys; print('WARN argv ' + repr(sys.argv[1:]))\n", encoding="utf-8")
    mod.LINKER, mod.BRIDGE = str(linker), str(bridge)

    mod.export_memory(mod.link_memory())

    out = capsys.readouterr().out
    assert (
        "['export', '--no-host-warn', '--only', '-slug-dead', '--skip-project', 'Proj One', "
        "'--skip-project', 'other']"
    ) in out, out
    assert "AVISO (memória): RECUSADO Proj One" in out and "AVISO (memória): ERRO other" in out


def test_the_bridge_warnings_reach_the_sync_output(world):
    """The bridge prints "[memory-bridge] WARN ...": since 2026-09-26 the sync looked for
    lines STARTING with WARN/PROTECTED, so none of them ever reached /resume."""
    write(
        world.a,
        "claude-memory/_hosts/OLDPC.json",
        json.dumps({"host": "OLDPC", "bridge_version": 5}),
    )

    out = sync(world.a)

    assert "sync: AVISO (memória): WARN host OLDPC runs bridge v5" in out, out


def publish_with_git(vault, rel, data, message):
    """Another PC's commit, made without brain_sync (its own sync is not under test here)."""
    write(vault, rel, json.dumps(data))
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "-m", message)
    git(vault, "push", "-q", "origin", "main")


def test_a_host_warning_reads_the_vault_after_the_pull_not_the_stale_disk(world):
    """2026-10-26: the Windows PC synced after a month away. Its disk still had the Mac's host
    file from 25/09 (v5) while origin had the Mac on v7 since 19/10. The export ran between
    the fetch and the rebase, read the stale file and printed "WARN host ... runs bridge v5"."""
    publish_with_git(
        world.a, "claude-memory/_hosts/MAC.json", {"host": "MAC", "bridge_version": 5}, "Mac on v5"
    )
    git(world.b, "pull", "-q", "--rebase", "origin", "main")  # WINPC's disk: the Mac still on v5
    (world.tmp / "claude-pc-a" / "projects").mkdir(
        parents=True
    )  # a real export: it publishes MAC.json
    assert "publicado" in sync(world.a, host="MAC")  # the Mac updates and publishes today's version

    out = sync(world.b, host="WINPC")

    assert "publicado" in out, out
    assert (
        json.loads(git(world.b, "show", "HEAD:claude-memory/_hosts/MAC.json"))["bridge_version"]
        != 5
    )
    assert "WARN host MAC" not in out, out


def test_a_host_on_an_old_bridge_is_named_in_the_sync_that_pulls_it(world):
    """The same order, other side: a host file that arrived WITH the pull was only seen by the
    next sync's export."""
    publish_with_git(
        world.a, "claude-memory/_hosts/OLDPC.json", {"host": "OLDPC", "bridge_version": 5}, "old PC"
    )

    out = sync(world.b, host="WINPC")

    assert "sync: AVISO (memória): WARN host OLDPC runs bridge v5" in out, out


def test_a_host_on_an_old_bridge_is_named_even_when_the_push_fails_after_the_pull(world):
    """The rebase ran, so the disk has the other PC's files, even though the push did not go."""
    publish_with_git(
        world.a, "claude-memory/_hosts/OLDPC.json", {"host": "OLDPC", "bridge_version": 5}, "old PC"
    )
    git(
        world.b, "config", "remote.origin.pushurl", str(world.tmp / "nowhere.git")
    )  # fetch works, push fails

    out = sync(world.b, host="WINPC")

    assert "offline" in out, out
    assert "sync: AVISO (memória): WARN host OLDPC runs bridge v5" in out, out


# ------------------------------------------------------------------ the setup repo itself (setup-sync)


@pytest.fixture
def setup_world(tmp_path):
    """~/claude-code-setup on two PCs: what ~/.claude links to, so what runs IS this checkout."""
    remote = tmp_path / "setup.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = clone(remote, tmp_path / "setup-seed", "SEED")
    write(seed, "scripts/brain_sync.py", "v1\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "v1")
    git(seed, "push", "-q", "origin", "main")
    return SimpleNamespace(
        remote=remote,
        mac=clone(remote, tmp_path / "setup-mac", "MAC"),
        win=clone(remote, tmp_path / "setup-win", "WIN"),
    )


def setup_sync(checkout):
    e = dict(os.environ, BRAIN_SETUP_DIR=str(checkout), BRAIN_SYNC_TIMEOUT="20")
    p = subprocess.run(
        [sys.executable, str(SYNC), "setup-sync"],
        env=e,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert p.returncode == 0
    return p.stdout


def publish_from(checkout, text):
    write(checkout, "scripts/brain_sync.py", text)
    git(checkout, "commit", "-q", "-am", text.strip())
    git(checkout, "push", "-q", "origin", "main")


def test_a_clean_setup_fast_forwards_to_what_the_other_pc_published(setup_world):
    """2026-09-26: the Mac shipped brain_sync v5 on 09-25 and this PC ran v4 until someone noticed."""
    publish_from(setup_world.mac, "v2 do Mac\n")

    out = setup_sync(setup_world.win)

    assert "atualizado" in out, out
    assert (setup_world.win / "scripts" / "brain_sync.py").read_text(
        encoding="utf-8"
    ) == "v2 do Mac\n"


def test_uncommitted_setup_edits_are_reported_and_nothing_is_pulled(setup_world):
    """The session_digest fix lived only in ~/.claude for a day: an edit nobody committed."""
    publish_from(setup_world.mac, "v2 do Mac\n")
    write(setup_world.win, "scripts/session_digest.py", "fix local\n")

    out = setup_sync(setup_world.win)

    assert "não commitad" in out and "session_digest.py" in out, out
    assert (setup_world.win / "scripts" / "brain_sync.py").read_text(encoding="utf-8") == "v1\n"


def test_unpushed_setup_commits_are_reported(setup_world):
    write(setup_world.win, "scripts/x.py", "x\n")
    git(setup_world.win, "add", "-A")
    git(setup_world.win, "commit", "-q", "-m", "local")

    out = setup_sync(setup_world.win)

    assert "não enviado" in out, out


def test_no_setup_checkout_is_silent(tmp_path):
    assert setup_sync(tmp_path / "nao-existe") == ""


def test_without_the_env_var_the_setup_is_the_checkout_the_script_runs_from(tmp_path):
    """The setup repo can be cloned under any name. ~/.claude/scripts links to its scripts/,
    so the script finds its own checkout instead of assuming ~/claude-code-setup, even when
    the BRAIN_SETUP_DIR written to settings.json does not reach the process."""
    remote = tmp_path / "setup.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = clone(remote, tmp_path / "seed", "SEED")
    write(seed, "scripts/brain_sync.py", SYNC.read_text(encoding="utf-8"))
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "v1")
    git(seed, "push", "-q", "origin", "main")
    mine = clone(remote, tmp_path / "any-name-setup", "WIN")
    write(seed, "scripts/extra.py", "x\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "v2")
    git(seed, "push", "-q", "origin", "main")
    env = {k: v for k, v in os.environ.items() if k != "BRAIN_SETUP_DIR"}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), BRAIN_SYNC_TIMEOUT="20")

    p = subprocess.run(
        [sys.executable, str(mine / "scripts" / "brain_sync.py"), "setup-sync"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert "atualizado" in p.stdout, p.stdout + p.stderr
    assert (mine / "scripts" / "extra.py").exists()


# ------------------------------------------------------------------ work notebook: local only


def test_local_only_never_fetches_or_pushes_a_vault_that_has_a_remote(world):
    """install.py sets BRAIN_LOCAL_ONLY=1 on the work notebook: a vault that arrives there with
    a remote (cloned from a personal PC) must not send the company's logs to it."""
    before = git(world.remote, "rev-parse", "main")
    write(world.a, "logs/p/%s.md" % TODAY, "log da empresa\n")
    write(world.b, "logs/p/outro.md", "do outro PC\n")
    git(world.b, "add", "-A")
    git(world.b, "commit", "-q", "-m", "outro PC")
    git(world.b, "push", "-q", "origin", "main")
    published = git(world.remote, "rev-parse", "main")

    out = sync(world.a, BRAIN_LOCAL_ONLY="1")

    assert "BRAIN_LOCAL_ONLY" in out, out
    assert git(world.remote, "rev-parse", "main") == published != before  # nothing pushed
    assert git(world.a, "log", "-1", "--format=%s") != "seed"  # committed locally
    assert clean(world.a)
    assert not (world.a / "logs" / "p" / "outro.md").exists()  # nothing fetched or merged
