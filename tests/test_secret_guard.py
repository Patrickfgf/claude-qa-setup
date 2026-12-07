"""secret_guard.py: PreToolUse hook that stops `git commit` when staged content looks secret.

Contract (code.claude.com/docs/en/hooks): exit 2 blocks the tool call and its stderr goes
to Claude; exit 0 with a JSON permissionDecision "ask" hands the call to the user; any
other exit code is a NON-blocking notice. The guard this replaces exited 1, so it never
blocked anything.

Secrets in this file are built by concatenation so that no scanner (this guard included)
sees a literal one when the file itself is committed.

Run: python -m pytest tests/test_secret_guard.py
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parents[1] / "scripts" / "secret_guard.py"

FAKE_AWS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
FAKE_GH_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def git(repo, *args):
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    git(r, "config", "user.email", "qa@example.com")
    git(r, "config", "user.name", "qa")
    (r / "README.md").write_text("seed\n", encoding="utf-8")
    git(r, "add", "README.md")
    git(r, "commit", "-q", "-m", "seed")
    return r


def stage(repo, name, content):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    git(repo, "add", name)


def run_guard(payload, cwd=None):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(GUARD)],
        input=raw,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
    )


def commit_payload(repo, command='git commit -m "wip"'):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}


def decision(out):
    return (
        json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"]
        if out.stdout.strip()
        else None
    )


def test_a_command_that_is_not_a_commit_is_allowed_silently(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(
        {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(repo)}
    )

    assert (out.returncode, out.stdout, out.stderr) == (0, "", "")


def test_unparseable_input_is_allowed(repo):
    out = run_guard("not json", cwd=repo)

    assert out.returncode == 0


def test_a_clean_commit_is_allowed_silently(repo):
    stage(repo, "app.py", "print('hello')\n")

    out = run_guard(commit_payload(repo))

    assert (out.returncode, out.stdout) == (0, "")


@pytest.mark.parametrize(
    "name", [".env", "config/.env.production", "certs/server.pem", "deploy.key", "id_rsa"]
)
def test_a_staged_secret_file_blocks_the_commit(repo, name):
    stage(repo, name, "x=1\n")

    out = run_guard(commit_payload(repo))

    assert out.returncode == 2, out.stderr
    assert name.split("/")[-1] in out.stderr


@pytest.mark.parametrize("name", [".env.example", ".env.sample", ".env.template"])
def test_an_env_template_is_not_a_secret_file(repo, name):
    stage(repo, name, "API_URL=\n")

    out = run_guard(commit_payload(repo))

    assert out.returncode == 0, out.stderr


@pytest.mark.parametrize("secret", [FAKE_AWS_KEY, FAKE_PRIVATE_KEY, FAKE_GH_TOKEN])
def test_a_high_confidence_secret_blocks_without_echoing_it(repo, secret):
    stage(repo, "src/settings.py", "X = 1\nVALUE = '%s'\n" % secret)

    out = run_guard(commit_payload(repo))

    assert out.returncode == 2
    assert "src/settings.py" in out.stderr and ":2" in out.stderr  # file and line, to find it
    assert secret not in out.stderr + out.stdout  # never copy the secret into Claude's context


def test_a_hardcoded_password_asks_the_user_instead_of_blocking(repo):
    stage(repo, "tests/test_login.py", 'password = "hunter22"\n')

    out = run_guard(commit_payload(repo))

    assert out.returncode == 0
    assert decision(out) == "ask"
    assert "hunter22" not in out.stdout


def test_a_password_read_from_the_environment_is_fine(repo):
    stage(repo, "tests/conftest.py", 'password = os.environ["APP_PASSWORD"]\n')

    out = run_guard(commit_payload(repo))

    assert (out.returncode, decision(out)) == (0, None)


def test_removing_a_secret_is_allowed(repo):
    stage(repo, "app.py", "TOKEN = '%s'\n" % FAKE_GH_TOKEN)
    git(repo, "commit", "-q", "-m", "oops")
    stage(repo, "app.py", "TOKEN = os.environ['TOKEN']\n")

    out = run_guard(commit_payload(repo))

    assert out.returncode == 0, out.stderr


def test_a_commit_after_cd_is_detected(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)
    (repo / "sub").mkdir()

    out = run_guard(commit_payload(repo, 'cd sub && git commit -m "x"'))

    assert out.returncode == 2


# The hook runs BEFORE the command: in `git add x && git commit`, x is not staged yet.
def test_git_add_in_the_same_command_is_checked_before_it_runs(repo):
    (repo / "app.py").write_text("KEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")

    out = run_guard(commit_payload(repo, 'git add app.py && git commit -m "x"'))

    assert out.returncode == 2, out.stderr


def test_an_untracked_env_file_blocks_git_add_all_and_commit(repo):
    (repo / ".env").write_text("DB_URL=x\n", encoding="utf-8")

    out = run_guard(commit_payload(repo, 'git add -A && git commit -m "x"'))

    assert out.returncode == 2 and ".env" in out.stderr


def test_a_pathspec_commit_checks_the_working_tree(repo):
    (repo / "README.md").write_text("seed\nKEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")

    out = run_guard(commit_payload(repo, 'git commit README.md -m "x"'))

    assert out.returncode == 2


def test_a_secret_file_staged_as_a_rename_blocks(repo):
    stage(repo, "notes.txt", "x\n")
    git(repo, "commit", "-q", "-m", "notes")
    git(repo, "mv", "notes.txt", "server.pem")

    out = run_guard(commit_payload(repo))

    assert out.returncode == 2 and "server.pem" in out.stderr


@pytest.mark.parametrize(
    "command",
    [
        'bash -c "git commit -m x"',
        "git --no-pager commit -m x",
        "git -c user.name=qa commit -m x",
        "GIT_AUTHOR_NAME=qa git commit -m x",
    ],
)
def test_commit_spellings_are_all_detected(repo, command):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo, command))

    assert out.returncode == 2, command


def test_a_git_command_that_only_mentions_commit_is_not_scanned(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo, "git log --grep=commit"))

    assert (out.returncode, out.stdout) == (0, "")


def test_an_added_line_that_looks_like_a_diff_header_does_not_hide_the_next_line(repo):
    stage(repo, "app.py", "++ /dev/null\nKEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo))

    assert out.returncode == 2


def test_git_dash_c_points_the_guard_at_that_repo(repo, tmp_path):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    out = run_guard(
        {
            "tool_name": "Bash",
            "cwd": str(elsewhere),
            "tool_input": {"command": 'git -C "%s" commit -m "x"' % repo},
        }
    )

    assert out.returncode == 2


def test_commit_all_checks_tracked_changes_that_are_not_staged_yet(repo):
    (repo / "README.md").write_text("seed\n%s\n" % FAKE_PRIVATE_KEY, encoding="utf-8")

    out = run_guard(commit_payload(repo, 'git commit -am "x"'))

    assert out.returncode == 2


def test_a_cd_into_a_missing_directory_asks_instead_of_allowing(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo, 'cd nao-existe && git commit -m "x"'))

    assert (out.returncode, decision(out)) == (0, "ask")


def test_a_git_add_inside_bash_dash_c_still_counts_as_staging(repo):
    (repo / "app.py").write_text("KEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")

    out = run_guard(commit_payload(repo, 'bash -c "git add app.py" && git commit -m "x"'))

    assert out.returncode == 2


def test_an_abbreviated_long_option_is_read_like_git_reads_it(repo):
    (repo / "README.md").write_text("seed\nKEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")

    out = run_guard(commit_payload(repo, 'git commit --al -m "x"'))

    assert out.returncode == 2


@pytest.mark.parametrize("command", [
    'GIT_INDEX_FILE=other.idx git commit -m "x"',
    'export GIT_DIR=elsewhere; git commit -m "x"',
    'C=commit; git $C -m "x"',
])
def test_commands_the_guard_cannot_follow_ask_the_user(repo, command):
    out = run_guard(commit_payload(repo, command))

    assert (out.returncode, decision(out)) == (0, "ask"), command


def test_quotes_inside_the_subcommand_do_not_hide_a_commit(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo, 'git com""mit -m "x"'))

    assert out.returncode == 2
