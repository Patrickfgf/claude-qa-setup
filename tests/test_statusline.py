"""statusline.py: the line of the personal machines, drawn without Node, network or credentials.

Every test runs the real script as Claude Code does: JSON on stdin, one line on stdout.

Run: python -m pytest tests/test_statusline.py
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "statusline.py"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
FULL = {
    "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
    "effort": {"level": "xhigh"},
    "context_window": {"used_percentage": 42},
    "rate_limits": {
        "five_hour": {"used_percentage": 0},
        "seven_day": {"used_percentage": 81},
    },
}


def run(data, cwd):
    payload = (
        data
        if isinstance(data, (str, bytes))
        else json.dumps(dict(data, workspace={"current_dir": str(cwd)}))
    )
    out = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=payload.encode("utf-8") if isinstance(payload, str) else payload,
        capture_output=True,
        cwd=str(cwd),
    )
    return out.returncode, ANSI.sub("", out.stdout.decode("utf-8")).strip()


def git(cwd, *args):
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "meu-projeto"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    (root / "a.txt").write_text("1\n2\n3\n", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "--no-verify", "-m", "start")
    return root


def test_the_full_line_matches_the_one_of_the_personal_machines(repo):
    code, line = run(FULL, repo)

    assert code == 0
    assert line == (
        "📁 meu-projeto | 🌿 main | 🟨 (+0,-0) | 🍎 Opus 5.5 | 🧠 xhigh"
        " | 📊 42.0% | 🗓️ 81.0% | 🔋 0.0%"
    )


def test_changes_count_unstaged_and_staged_lines(repo):
    (repo / "a.txt").write_text("1\nnovo\n", encoding="utf-8")  # 1 insertion, 2 deletions
    (repo / "b.txt").write_text("x\ny\n", encoding="utf-8")
    git(repo, "add", "b.txt")  # 2 staged insertions

    _, line = run(FULL, repo)

    assert "🟨 (+3,-2)" in line


def test_a_subfolder_shows_the_name_of_the_repo(repo):
    sub = repo / "src" / "deep"
    sub.mkdir(parents=True)

    _, line = run(FULL, sub)

    assert line.startswith("📁 meu-projeto | 🌿 main")


def test_a_detached_head_shows_the_commit(repo):
    git(repo, "checkout", "-q", "--detach")

    _, line = run(FULL, repo)

    assert re.search(r"🌿 HEAD@[0-9a-f]{7,}", line), line


def test_outside_a_repo_there_is_only_the_folder(tmp_path):
    folder = tmp_path / "solta"
    folder.mkdir()

    _, line = run(FULL, folder)

    assert line.startswith("📁 solta | 🍎 Opus 5.5")
    assert "🌿" not in line and "🟨" not in line


def test_segments_without_data_are_left_out(repo):
    """rate_limits arrive only after the first answer, and only for claude.ai subscribers."""
    data = {"model": {"display_name": "Sonnet 5.5"}}

    _, line = run(data, repo)

    assert line == "📁 meu-projeto | 🌿 main | 🟨 (+0,-0) | 🍎 Sonnet 5.5"


def test_context_is_computed_from_current_usage_when_the_percentage_is_missing(repo):
    data = {
        "context_window": {
            "context_window_size": 200000,
            "current_usage": {
                "input_tokens": 10000,
                "output_tokens": 99999,  # output does not fill the context
                "cache_creation_input_tokens": 20000,
                "cache_read_input_tokens": 30000,
            },
        }
    }

    _, line = run(data, repo)

    assert line.endswith("📊 30.0%")


@pytest.mark.parametrize("value", [True, "abc", None, float("nan"), [1]])
def test_values_that_are_not_numbers_are_left_out(repo, value):
    data = {"context_window": {"used_percentage": value}}
    payload = json.dumps(dict(data, workspace={"current_dir": str(repo)}), allow_nan=True)

    code, line = run(payload, repo)

    assert code == 0 and "📊" not in line


def test_percentages_are_clamped(repo):
    data = {
        "rate_limits": {"seven_day": {"used_percentage": 140}, "five_hour": {"used_percentage": -3}}
    }

    _, line = run(data, repo)

    assert line.endswith("🗓️ 100.0% | 🔋 0.0%")


@pytest.mark.parametrize("payload", ["", "{quebrado", "[1, 2]", b"\xff\xfe\x00"])
def test_bad_input_still_prints_a_line_and_exits_0(repo, payload):
    code, line = run(payload, repo)

    assert code == 0
    assert line.startswith("📁 meu-projeto")


def test_colors_are_reset_after_every_segment(repo):
    out = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(dict(FULL, workspace={"current_dir": str(repo)})).encode("utf-8"),
        capture_output=True,
    )

    text = out.stdout.decode("utf-8")
    assert text.count("\x1b[0m") == 8
    assert text.startswith("\x1b[36m📁 meu-projeto\x1b[0m")
