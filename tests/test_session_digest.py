"""session_digest.py: the user's turns survive, the harness's text does not.

Pins the 2026-09-25 fix: the old inline filter dropped every turn starting with "<",
so a session driven by `!` commands reached the /end-session extractor as 2 prompts in
508 bytes. Harness text is now dropped by isMeta and by a closed list of known tags.

Run: uv run --with pytest pytest tests/
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIGESTER = ROOT / "scripts" / "session_digest.py"

_spec = importlib.util.spec_from_file_location("session_digest", DIGESTER)
assert _spec is not None and _spec.loader is not None
sd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sd)


def user(content, **extra):
    return {"type": "user", "message": {"role": "user", "content": content}, **extra}


def transcript(tmp_path, events, raw_lines=()):
    path = tmp_path / "session.jsonl"
    lines = [json.dumps(e, ensure_ascii=False) for e in events] + list(raw_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def digest(tmp_path, events, raw_lines=()):
    return sd.build_digest(transcript(tmp_path, events, raw_lines))


# ------------------------------------------------------------------ what the user did

def test_a_typed_prompt_is_kept(tmp_path):
    assert digest(tmp_path, [user("conserta o sync")]) == ["conserta o sync"]


def test_a_long_prompt_is_truncated_with_an_ellipsis(tmp_path):
    [entry] = digest(tmp_path, [user("x" * (sd.PROMPT_MAX + 50))])

    assert entry == "x" * sd.PROMPT_MAX + "…"


def test_a_slash_command_keeps_its_name_and_args(tmp_path):
    text = ("<command-message>resume</command-message>\n<command-name>/resume</command-name>\n"
            "<command-args>conserta o erro de sync</command-args>")

    assert digest(tmp_path, [user(text)]) == ["/resume conserta o erro de sync"]


def test_a_command_name_without_slash_gets_one(tmp_path):
    text = "<command-name>end-session</command-name><command-args></command-args>"

    assert digest(tmp_path, [user(text)]) == ["/end-session"]


def test_a_command_with_only_a_message_tag_is_not_a_bare_slash(tmp_path):
    assert digest(tmp_path, [user("<command-message>resume</command-message>")]) == ["/resume"]


def test_a_command_tag_without_any_name_is_dropped(tmp_path):
    assert digest(tmp_path, [user("<command-message></command-message>")]) == []


def test_text_typed_after_the_command_block_is_kept(tmp_path):
    text = ("<command-message>resume</command-message>\n<command-name>/resume</command-name>\n"
            "<command-args>a</command-args>\ne depois olha o sync")

    assert digest(tmp_path, [user(text)]) == ["/resume a e depois olha o sync"]


def test_an_inlined_skill_body_after_the_command_block_is_not_kept(tmp_path):
    content = [{"type": "text", "text": "<command-message>resume</command-message>\n"
                                        "<command-name>/resume</command-name>"},
               {"type": "text", "text": "Base directory for this skill: ~/.claude/skills/resume\n# resume\n..."}]

    assert digest(tmp_path, [user(content)]) == ["/resume"]


def test_a_session_started_by_a_bare_slash_command_is_not_empty(tmp_path):
    """The command turn is kept; the skill body the harness injects (isMeta) is not."""
    events = [user("<command-message>resume</command-message>\n<command-name>/resume</command-name>"),
              user([{"type": "text", "text": "Base directory for this skill: x\n# resume\n" + "corpo " * 500}],
                   isMeta=True)]

    assert digest(tmp_path, events) == ["/resume"]


def test_a_command_with_a_huge_trailing_body_stays_within_the_prompt_limit(tmp_path):
    text = "<command-name>/x</command-name>\n" + "corpo " * 500

    [entry] = digest(tmp_path, [user(text)])

    assert entry.startswith("/x corpo") and len(entry) == sd.PROMPT_MAX + 1


def test_a_shell_turn_carries_a_one_line_summary_of_its_output(tmp_path):
    events = [
        user("<bash-input>git status --short</bash-input>"),
        user("<bash-stdout> M scripts/brain_sync.py\nwarning: in the working copy of 'x', CRLF will be replaced"
             "</bash-stdout><bash-stderr>Shell cwd was reset to C:\\x\nfatal: boom</bash-stderr>"),
    ]

    [entry] = digest(tmp_path, events)

    assert entry.startswith("! git status --short\n   ↳ ")
    assert "M scripts/brain_sync.py" in entry and "stderr: fatal: boom" in entry
    assert "CRLF will be replaced" not in entry and "Shell cwd was reset" not in entry


def test_shell_output_without_a_shell_turn_before_it_is_not_attached(tmp_path):
    events = [user("oi"), user("<bash-stdout>solto</bash-stdout><bash-stderr></bash-stderr>")]

    assert digest(tmp_path, events) == ["oi"]


def test_a_prompt_that_merely_starts_with_a_bracket_is_kept(tmp_path):
    """The old filter dropped anything starting with "<"."""
    assert digest(tmp_path, [user("<3 valeu")]) == ["<3 valeu"]


def test_pasted_content_tags_are_stripped_but_the_text_stays(tmp_path):
    text = '<pasted_content id="abc">o log colado</pasted_content>'

    assert digest(tmp_path, [user(text)]) == ["o log colado"]


def test_list_shaped_content_joins_text_blocks_only(tmp_path):
    content = [{"type": "text", "text": "olha"}, {"type": "image", "source": {}},
               {"type": "text", "text": "isso"}]

    assert digest(tmp_path, [user(content)]) == ["olha isso"]


def test_accents_survive_the_round_trip_to_the_digest_file(tmp_path):
    out = tmp_path / "digest.md"

    rc = sd.main(["session_digest.py", str(transcript(tmp_path, [user("não perca o Café")])), str(out)])

    assert rc == 0 and "não perca o Café" in out.read_text(encoding="utf-8")


# ------------------------------------------------------------------ what the harness injected

def test_meta_turns_are_dropped(tmp_path):
    events = [user("Base directory for this skill: ~/.claude/skills/resume ...", isMeta=True),
              user("corpo do skill sem prefixo conhecido", isMeta=True)]

    assert digest(tmp_path, events) == []


def test_known_harness_notices_are_dropped(tmp_path):
    notices = ["<system-reminder>x</system-reminder>", "<task-notification>done</task-notification>",
               "<local-command-stdout>ok</local-command-stdout>", "[Request interrupted by user]",
               "Caveat: the messages below were generated", "Base directory for this skill: x"]

    assert digest(tmp_path, [user(n) for n in notices]) == []


def test_tool_results_and_other_events_are_ignored(tmp_path):
    events = [user([{"type": "tool_result", "tool_use_id": "t1", "content": "saída"}]),
              {"type": "assistant", "message": {"content": "resposta"}},
              user("   ")]

    assert digest(tmp_path, events) == []


def test_invalid_json_lines_are_skipped(tmp_path):
    assert digest(tmp_path, [user("antes")],
                  raw_lines=["{truncated", "", "null", "[1, 2]", '{"type": "user", "message": "str"}']) == ["antes"]


# ------------------------------------------------------------------ CLI

def test_render_numbers_the_turns_under_a_count_header():
    text = sd.render(["a", "b"])

    assert text.startswith("# Turnos do usuário nesta sessão (2)\n") and "1. a\n" in text and "2. b\n" in text


def test_wrong_arguments_exit_2_with_usage():
    p = subprocess.run([sys.executable, str(DIGESTER)], capture_output=True, text=True, encoding="utf-8")

    assert p.returncode == 2 and "usage" in p.stderr
