"""Every test gets its own CLAUDE_DIR, inherited by every subprocess it starts.

brain_sync.py exports Claude's memory on every sync (memory_bridge.py export). A test
that built its env from os.environ without CLAUDE_DIR ran that export against the real
~/.claude and wrote its memory_bridge_state.json there (2026-09-26). Tests that need a
specific Claude dir still set CLAUDE_DIR (or HOME) themselves; this is only the floor.
"""

import pytest


@pytest.fixture(autouse=True)
def isolated_claude_dir(tmp_path, monkeypatch):
    claude = tmp_path / "claude-default"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_DIR", str(claude))
    return claude
