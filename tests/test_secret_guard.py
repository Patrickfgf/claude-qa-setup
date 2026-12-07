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
import os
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


def run_guard(payload, cwd=None, **env):
    raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return subprocess.run(
        [sys.executable, str(GUARD)],
        input=raw,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        env=dict(os.environ, **env),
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


@pytest.mark.parametrize(
    "command",
    [
        'GIT_INDEX_FILE=other.idx git commit -m "x"',
        'export GIT_DIR=elsewhere; git commit -m "x"',
        'C=commit; git $C -m "x"',
    ],
)
def test_commands_the_guard_cannot_follow_ask_the_user(repo, command):
    out = run_guard(commit_payload(repo, command))

    assert (out.returncode, decision(out)) == (0, "ask"), command


def test_quotes_inside_the_subcommand_do_not_hide_a_commit(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    out = run_guard(commit_payload(repo, 'git com""mit -m "x"'))

    assert out.returncode == 2


# ---------------------------------------------------------------- daily-use regressions


def test_a_path_with_accents_is_read_as_utf8_whatever_the_locale(tmp_path):
    r = tmp_path / "João Área"
    r.mkdir()
    git(r, "init", "-q")
    stage(r, "certs/k.pem", "x\n")

    out = run_guard(commit_payload(r), PYTHONUTF8="0", PYTHONIOENCODING="")

    assert out.returncode == 2, out.stdout + out.stderr


@pytest.mark.parametrize("suffix", ["2>&1", "2>/dev/null", "> out.txt"])
def test_a_redirection_is_not_a_pathspec(repo, suffix):
    (repo / ".env").write_text(
        "X=1\n", encoding="utf-8"
    )  # untracked: a plain commit does not take it

    out = run_guard(commit_payload(repo, 'git commit -m "x" ' + suffix))

    assert (out.returncode, out.stdout) == (0, ""), out.stderr


@pytest.mark.parametrize(
    "command",
    [
        'gh pr create --title t --body "run git add . && git commit"',
        'echo "git commit -a"',
        'grep -rn "git add -A && git commit" docs',
    ],
)
def test_text_that_mentions_a_commit_is_not_a_commit(repo, command):
    (repo / ".env").write_text("X=1\n", encoding="utf-8")

    out = run_guard(commit_payload(repo, command))

    assert (out.returncode, out.stdout) == (0, ""), out.stderr


def test_a_heredoc_message_with_an_apostrophe_is_fine(repo):
    stage(repo, "app.py", "print('ok')\n")

    out = run_guard(
        commit_payload(repo, "git commit -F - <<'EOF'\nfix: don't break the build\nEOF")
    )

    assert (out.returncode, out.stdout) == (0, ""), out.stderr


def test_reading_the_aws_secret_from_the_environment_is_fine(repo):
    stage(
        repo,
        "app.py",
        "aws_secret_access_key = os.environ['AWS_SECRET_ACCESS_KEY']\n"
        "client = boto3.client('s3', aws_secret_access_key=secret_key)\n",
    )

    out = run_guard(commit_payload(repo))

    assert (out.returncode, out.stdout) == (0, ""), out.stderr


def test_a_literal_aws_secret_still_blocks(repo):
    stage(
        repo,
        "app.py",
        "aws_secret_access_key = '%s'\n" % ("wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY"),
    )

    assert run_guard(commit_payload(repo)).returncode == 2


@pytest.mark.parametrize(
    "line",
    [
        '{"password": "hunter2hunter2"}',
        "DATABASE_URL=postgres://app:" + "s3cr3tpw@db.local/app",
    ],
)
def test_config_style_passwords_ask(repo, line):
    stage(repo, "config.json", line + "\n")

    out = run_guard(commit_payload(repo))

    assert (out.returncode, decision(out)) == (0, "ask")


@pytest.mark.parametrize("line", ['tokenizer = "gpt2-xl"', 'secret_name = "my-secret"'])
def test_names_that_only_contain_a_keyword_do_not_ask(repo, line):
    stage(repo, "app.py", line + "\n")

    out = run_guard(commit_payload(repo))

    assert (out.returncode, out.stdout) == (0, "")


def test_a_utf16_file_is_scanned(repo):
    (repo / "out.txt").write_bytes(("KEY=%s\n" % FAKE_AWS_KEY).encode("utf-16"))

    out = run_guard(commit_payload(repo, 'git add -A && git commit -m "x"'))

    assert out.returncode == 2


def test_too_many_untracked_files_ask_instead_of_scanning_forever(repo):
    for i in range(10):
        (repo / ("f%d.txt" % i)).write_text("x\n", encoding="utf-8")

    out = run_guard(
        commit_payload(repo, 'git add -A && git commit -m "x"'), SECRET_GUARD_MAX_FILES="5"
    )

    assert (out.returncode, decision(out)) == (0, "ask")


@pytest.mark.skipif(os.name != "nt", reason="Git Bash paths exist only on Windows")
def test_a_git_bash_path_after_cd_is_understood(repo):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)
    drive, rest = os.path.splitdrive(str(repo))
    msys = "/" + drive[0].lower() + rest.replace("\\", "/")

    out = run_guard(commit_payload(repo, 'cd "%s" && git commit -m "x"' % msys))

    assert out.returncode == 2, out.stdout + out.stderr


# ---------------------------------------------------------------- review round 4

@pytest.mark.parametrize("command", [
    'if true; then git commit -m "x"; fi',
    '{ git commit -m "x"; }',
    '! git commit -m "x"',
    'env -i git commit -m "x"',
    'time -p git commit -m "x"',
])
def test_a_commit_behind_a_keyword_or_wrapper_option_is_seen(repo, command):
    stage(repo, "app.py", "KEY = '%s'\n" % FAKE_AWS_KEY)

    assert run_guard(commit_payload(repo, command)).returncode == 2


@pytest.mark.parametrize("command", [
    "bash <<'EOF'\ngit add -A && git commit -m x\nEOF",
    "cat <<'EOF' | bash\ngit add -A && git commit -m x\nEOF",
    'bash <<< "git add -A && git commit -m x"',
])
def test_a_script_fed_to_a_shell_on_stdin_is_checked(repo, command):
    (repo / "app.py").write_text("KEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")

    assert run_guard(commit_payload(repo, command)).returncode == 2


def test_a_heredoc_that_is_only_text_is_still_ignored(repo):
    (repo / "app.py").write_text("KEY = '%s'\n" % FAKE_AWS_KEY, encoding="utf-8")  # untracked, not staged

    out = run_guard(commit_payload(repo, "cat > notes.md <<'EOF'\nthen run git add -A && git commit\nEOF"))

    assert (out.returncode, out.stdout) == (0, ""), out.stderr


@pytest.mark.parametrize("command", ['cd "$REPO" && git commit -m "x"', 'cd - && git commit -m "x"',
                                     'popd && git commit -m "x"'])
def test_cd_to_a_directory_the_guard_cannot_know_asks(repo, command):
    out = run_guard(commit_payload(repo, command))

    assert (out.returncode, decision(out)) == (0, "ask")


@pytest.mark.parametrize("line", [
    'PASSWORD_PROD = "hunter2hunter2"',
    'secretKey: "abcd1234abcd"',
    'accessToken = "abcd1234abcd"',
    'client_secret_value = "abcd1234abcd"',
    'authtoken = "abcd1234abcd"',
    'ACCESSTOKEN = "abcd1234abcd"',
    'password_for_the_reporting_service_in_staging = "abcd1234abcd"',
    'password_' + 'x' * 40 + ' = "abcd1234abcd"',
])
def test_secret_names_with_a_suffix_still_ask(repo, line):
    stage(repo, "app.py", line + "\n")

    out = run_guard(commit_payload(repo))

    assert (out.returncode, decision(out)) == (0, "ask")


@pytest.mark.parametrize("line", ['token_url = "https://auth.local/token"', 'password_file = "/run/pw.txt"',
                                  'tokenizers = "gpt2-xl"'])
def test_secret_names_with_a_benign_suffix_do_not_ask(repo, line):
    stage(repo, "app.py", line + "\n")

    out = run_guard(commit_payload(repo))

    assert (out.returncode, out.stdout) == (0, "")


def test_a_scan_past_its_time_budget_asks(repo):
    stage(repo, "app.py", "x = 1\n")

    out = run_guard(commit_payload(repo), SECRET_GUARD_BUDGET_S="0")

    assert (out.returncode, decision(out)) == (0, "ask")
    assert "passou de 0 s" in out.stdout
