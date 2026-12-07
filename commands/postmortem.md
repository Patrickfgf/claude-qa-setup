Self-review of work done in this session, BEFORE merging or closing the task. Catches cargo-cult code, hidden shortcuts, and decisions worth ADRing.

This is different from `/code-review`:
- `/code-review` reviews a PR or branch (external, third-party perspective)
- `/postmortem` is a personal retrospective on what *I* (Claude, in this session) just produced — including reasoning quality, not just code quality

## Steps

### 1. Inventory what changed in this session

Look at:
- The TodoList state (completed items)
- Files Edit/Write was called on
- `git status` and `git diff` (staged + unstaged)
- Any commits made this session

Build a list of files touched. Skip boilerplate (config tweaks, docs unless rich).

### 2. Walk each changed file with these questions

For each non-trivial file, ask honestly:

**Cargo cult check**
- Did I add code because "it felt right" without naming the principle?
- Did I copy a pattern from elsewhere without verifying it applies here?

**Shortcut audit**
- Are there `TODO`/`FIXME`/`HACK` comments I introduced?
- Hardcoded values that should be config?
- `try/except` blocks that swallow errors instead of handling them?
- Tests I skipped because "it's obvious"?

**Consistency check**
- Does this match the existing patterns in the file/module/project?
- If I deviated, did I justify it (in commit msg or comment)?

**Decision check**
- Did I make any design choice with multiple valid alternatives?
- If yes — is it documented? Should it be an ADR?

**Reasoning quality** (this is the meta layer)
- Where did I jump to a solution without considering alternatives?
- Did I assume something the user said when they didn't?
- Did I confuse "the user said yes to A" with "the user said yes to A and B"?

### 3. Output the report

Use this exact structure:

```
🟢 Solid work
  - <file:line>: <one-line why this is good>
  ...

🟡 Worth a second look
  - <file:line>: <specific concern + suggested action>
  ...

🔴 Should fix before continuing
  - <file:line>: <issue + why it's blocking>
  ...

📝 ADR candidates
  - <decision>: <one-sentence framing — why this is non-trivial>
  ...

🧠 Lessons (for memory or CLAUDE.md)
  - <pattern observation that would have prevented a 🟡 or 🔴>
  ...
```

### 4. Don't fix anything in this command

`/postmortem` only reports. The user decides which 🔴 to fix, which 📝 to write up, which 🧠 to save to memory.

If the user wants action after the report, they can:
- Ask to fix specific 🔴 items
- Run `/scaffold-doc adr` (or similar) for ADR candidates
- Save 🧠 lessons via the auto-memory system

### 5. Honest > performative

- If everything is solid, the report is short. Don't invent issues to look thorough.
- If there are real 🔴 items, name them — even if it means walking back recent claims of "done".
- The point is to catch problems while the context is fresh, not to demonstrate process.

$ARGUMENTS
