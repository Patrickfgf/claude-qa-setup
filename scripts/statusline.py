#!/usr/bin/env python3
"""statusline.py — the Claude Code status line of this setup.

    📁 repo | 🌿 branch | 🟨 (+ins,-del) | 🍎 model | 🧠 effort | 📊 context | 🗓️ week | 🔋 5h

The same line the personal machines draw with ccstatusline, written again in plain Python
so the work notebook needs no Node and no third-party package. That matters for more than
the install: when the JSON from Claude Code has no rate_limits yet, ccstatusline reads the
OAuth token in ~/.claude/.credentials.json and calls the usage API. This script reads only
the JSON on stdin and git in the session's folder: no network, no credentials.

Where each segment comes from:
  📁  name of the git top-level folder (the session's folder outside a repo)
  🌿  current branch (HEAD@<sha> when detached)
  🟨  insertions and deletions, unstaged plus staged (git diff --shortstat, twice)
  🍎  model.display_name        🧠  effort.level
  📊  context_window.used_percentage (or computed from current_usage)
  🗓️  rate_limits.seven_day     🔋  rate_limits.five_hour
A segment without data is left out: rate_limits only arrive for claude.ai subscribers, after
the first answer of a session.

It never fails. A status line that crashes shows an error in every session, so whatever
goes wrong it prints what it has and exits 0. git runs with --no-optional-locks: the line
refreshes every few seconds and must not take the index lock from the user's own commands.

Settings (install.py writes this):
  "statusLine": {"type": "command", "command": "python3 ~/.claude/scripts/statusline.py"}
"""

import json
import math
import os
import re
import subprocess
import sys

GIT_TIMEOUT_S = 2
SEPARATOR = " | "
COLORS = {"cyan": "36", "green": "32", "yellow": "33", "magenta": "35"}
INSERTIONS = re.compile(r"(\d+) insertions?\(\+\)")
DELETIONS = re.compile(r"(\d+) deletions?\(-\)")
USAGE = (  # (keys in the JSON, icon, color), in the order of the line
    (("context_window", "used_percentage"), "📊", "cyan"),
    (("rate_limits", "seven_day", "used_percentage"), "🗓️", "magenta"),
    (("rate_limits", "five_hour", "used_percentage"), "🔋", "green"),
)


def dig(data, *keys):
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def number(value):
    """A finite float, or None. bool is not a number here, though Python says it is."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        value = float(value)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def percent(value):
    value = number(value)
    return None if value is None else "%.1f%%" % max(0.0, min(100.0, value))


def context_used(data):
    """used_percentage when Claude Code sends it; else the tokens of current_usage over the
    window size, counted the way ccstatusline counts them (input plus cache, not output)."""
    window = dig(data, "context_window")
    used = number(dig(window, "used_percentage"))
    if used is not None:
        return used
    size = number(dig(window, "context_window_size"))
    usage = dig(window, "current_usage")
    if not size or not isinstance(usage, dict):
        return None
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return sum(number(usage.get(k)) or 0.0 for k in keys) / size * 100


def git(cwd, *args):
    """stdout of a git command, or None when git is missing, fails or takes too long."""
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "--no-optional-locks", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def changes(cwd):
    insertions = deletions = 0
    for args in (("diff", "--shortstat"), ("diff", "--cached", "--shortstat")):
        stat = git(cwd, *args) or ""
        found = INSERTIONS.search(stat)
        insertions += int(found.group(1)) if found else 0
        found = DELETIONS.search(stat)
        deletions += int(found.group(1)) if found else 0
    return insertions, deletions


def git_segments(cwd):
    top = git(cwd, "rev-parse", "--show-toplevel")
    folder = os.path.basename(os.path.normpath(top or cwd)) or cwd
    if top is None:
        return [("📁 " + folder, "cyan")]
    branch = git(cwd, "branch", "--show-current") or "HEAD@" + (
        git(cwd, "rev-parse", "--short", "HEAD") or "?"
    )
    return [
        ("📁 " + folder, "cyan"),
        ("🌿 " + branch, "green"),
        ("🟨 (+%d,-%d)" % changes(cwd), "yellow"),
    ]


def segments(data):
    cwd = dig(data, "workspace", "current_dir") or dig(data, "cwd") or os.getcwd()
    found = git_segments(str(cwd))
    model = dig(data, "model", "display_name") or dig(data, "model", "id")
    if isinstance(model, str) and model:
        found.append(("🍎 " + model, "green"))
    effort = dig(data, "effort", "level")
    if isinstance(effort, str) and effort:
        found.append(("🧠 " + effort, "yellow"))
    for keys, icon, color in USAGE:
        value = context_used(data) if keys[0] == "context_window" else dig(data, *keys)
        shown = percent(value)
        if shown is not None:
            found.append((icon + " " + shown, color))
    return found


def render(data):
    return SEPARATOR.join(
        "\033[%sm%s\033[0m" % (COLORS[color], text) for text, color in segments(data)
    )


def read_input():
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        data = json.loads(raw) if raw.strip() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def main():
    try:
        line = render(read_input())
    except Exception:  # noqa: BLE001 - see the docstring: never fail
        line = "📁 " + os.path.basename(os.getcwd())
    sys.stdout.buffer.write((line + "\n").encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
