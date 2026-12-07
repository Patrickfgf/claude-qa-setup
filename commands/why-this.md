Archeology for a piece of code: explain WHY it exists, not what it does.

## Argument

`$ARGUMENTS` = file path, function name, class name, or line range. Examples:
- `/why-this src/auth/middleware.py`
- `/why-this calculate_tax_brazil`
- `/why-this src/api/views.py:42-89`

If empty, ask the user what to investigate.

## Steps

### 1. Locate the target

Resolve `$ARGUMENTS` to a concrete file + line range:
- File path → entire file
- Function/class name → grep across the project, narrow to one definition (if multiple, ask which)
- Line range → exact range as given

### 2. Pull the history

Run these (read-only, no edits):

```bash
git log --follow --patch --date=short --pretty='format:%h | %ad | %an | %s%n%b' -- <path>
git blame -L <line_range> <path>
```

For function-level history, also:
```bash
git log --follow -L :<function_name>:<path>
```

Skip merge commits and trivial bumps (only docs/version/lint). Focus on commits that meaningfully changed the target.

### 3. Cross-reference

- **Callers**: `grep -rn "<symbol>" --include='*.<ext>'` to find who depends on this
- **ADRs**: scan `docs/`, `docs/adr/`, `docs/superpowers/`, `architecture/` for mentions
- **CHANGELOG**: search for the symbol or related feature
- **Issues / PRs**: if a commit message references `#<num>` or PR URL, fetch via `gh issue view` or `gh pr view` to read the discussion

### 4. Build the narrative

Synthesize into 4 sections:

```
## Original intent
<2-3 sentences: who introduced this, when, why — sourced from the introducing commit + PR>

## Evolution
<bullet list of key commits that changed this, with date + 1-line summary of what changed and why>

## Current callers
<who depends on this code today — file paths or modules>

## Why it looks like this
<the explanation a new teammate would need: hidden constraints, prior incidents that shaped the code, abandoned approaches, scoping decisions>
```

### 5. Suggestion (only if warranted)

If during the investigation you spotted something that looks like dead weight or a pattern that aged poorly, add ONE optional section:

```
## Worth questioning
<specific suggestion + risk + how to validate before changing>
```

Be conservative here. The point of `/why-this` is to *understand*, not to refactor. If you're unsure whether a change is safe, don't suggest it.

### 6. When the trail runs cold

If git history is sparse (few commits, no PR links, no ADRs), say so explicitly:

```
## Why it looks like this
History is thin — earliest commit just says "<msg>". No ADR or PR discussion found.
Best hypothesis from surrounding code: <inference>
Confidence: low. Talk to the original author or run /postmortem when this is touched.
```

Honest "I don't know" beats invented explanations.

$ARGUMENTS
