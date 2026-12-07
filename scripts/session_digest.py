"""Distill a Claude Code session transcript (.jsonl) into a small Markdown digest.

Used by the /end-session skill (step 2b): the raw transcript can pass 90 MB and
blow the extractor subagent's context, while the user's own turns are the
skeleton of the session and fit in a few KB.

A "turn" is anything the user did: a typed prompt, a `/command args`, or a
`! shell command` (with a short summary of its output). Harness text is dropped
two ways: injected bodies (skill text, subagent hand-backs) by their isMeta
flag, and the few unflagged notices by a CLOSED list of known tags. A bare "<"
is never enough: that silently dropped real turns ("<3 valeu", pasted HTML),
and an unknown tag leaking into the digest is visible, a lost turn is not.
"""
import html
import json
import re
import sys

USAGE = "usage: python session_digest.py <session.jsonl> <digest.md>"
PROMPT_MAX = 400
OUTPUT_MAX = 300

# Harness notices that arrive WITHOUT isMeta (seen across 23 real transcripts).
_NOISE_PREFIXES = ("<task-notification", "<system-reminder", "<local-command-",
                   "[Request interrupted", "Caveat:", "Base directory for this skill")
_PASTED_TAG = re.compile(r"</?pasted_content[^>]*>")
_COMMAND_BLOCKS = re.compile(
    r"<(command-message|command-name|command-args|skill-format)>.*?</\1>", re.S)


def _tag(name, text):
    match = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return match.group(1).strip() if match else ""


def _truncate(text, limit):
    return text[:limit] + ("…" if len(text) > limit else "")


def _text_of(content):
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text")
    return content


def _command(text):
    """`/name args [typed text]` for a slash-command turn, or "" when it has no name.

    The name comes from <command-name>, falling back to <command-message> (some
    turns carry only that tag: without the fallback they became a bare "/").
    Text left over once the command tags are removed is kept, unless it is a
    skill body the harness inlined ("Base directory for this skill..."): the
    expanded body is not something the user typed.
    """
    name = _tag("command-name", text) or _tag("command-message", text)
    if not name:
        return ""
    name = name if name.startswith("/") else "/" + name
    rest = _COMMAND_BLOCKS.sub("", text).strip()
    if rest.startswith(_NOISE_PREFIXES):
        rest = ""
    return " ".join(part for part in (name, _tag("command-args", text), rest) if part)


def _squeezed_lines(text, skip_prefix):
    lines = (" ".join(ln.split()) for ln in html.unescape(text).splitlines())
    return [ln for ln in lines if ln and not ln.startswith(skip_prefix)]


def _shell_output(text):
    """One-line summary of a `!` command's output.

    Drops git's line-ending warnings and the harness's own "Shell cwd was reset"
    notice, and squeezes the column padding of diffstats: the 300 characters are
    for what the command did, not for whitespace.
    """
    lines = _squeezed_lines(_tag("bash-stdout", text), "warning:")
    lines += [f"stderr: {ln}" for ln in
              _squeezed_lines(_tag("bash-stderr", text), "Shell cwd was reset")]
    return _truncate(" | ".join(lines), OUTPUT_MAX)


def _entry(text):
    """Map one user turn to a digest entry, or None when it is harness noise."""
    if text.startswith("<bash-input>"):
        return "! " + _truncate(_tag("bash-input", text), PROMPT_MAX)
    if text.startswith(("<command-message>", "<command-name>")):
        command = _command(text)
        return _truncate(command, PROMPT_MAX) if command else None
    text = _PASTED_TAG.sub("", text).strip()
    if not text or text.startswith(_NOISE_PREFIXES):
        return None
    return _truncate(text, PROMPT_MAX)


def _user_texts(src):
    with open(src, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                event = json.loads(line)
            except Exception:
                continue
            # A valid JSON line that is not a user event object (null, a list, a string
            # message) is skipped like an invalid one: one odd line must not kill the digest.
            if not isinstance(event, dict) or event.get("type") != "user" or event.get("isMeta"):
                continue
            message = event.get("message")
            text = _text_of(message.get("content")) if isinstance(message, dict) else None
            if isinstance(text, str) and text.strip():
                yield text.strip()


def build_digest(src):
    """Return the user's turns, in order, as digest entries (one string each)."""
    entries = []
    after_shell = False
    for text in _user_texts(src):
        if text.startswith(("<bash-stdout>", "<bash-stderr>")):
            summary = _shell_output(text)
            if after_shell and summary:
                entries[-1] += f"\n   ↳ {summary}"
            after_shell = False
            continue
        entry = _entry(text)
        if entry:
            entries.append(entry)
            after_shell = entry.startswith("! ")
    return entries


def render(entries):
    lines = [f"# Turnos do usuário nesta sessão ({len(entries)})\n"]
    lines += [f"{i}. {entry}\n" for i, entry in enumerate(entries, 1)]
    return "\n".join(lines) + "\n"


def main(argv):
    if len(argv) != 3:
        print(USAGE, file=sys.stderr)
        return 2
    with open(argv[2], "w", encoding="utf-8") as out:
        out.write(render(build_digest(argv[1])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
