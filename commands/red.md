Force the RED phase of TDD: write a failing test BEFORE any implementation. Stop at RED — do not advance to GREEN.

## Argument

`$ARGUMENTS` = the behavior to test (e.g., "calculate tax for invoices over 10k", "user can reset password via email link"). If empty, ask the user what to test.

## Steps

### 1. Understand the behavior

If `$ARGUMENTS` is unclear or missing, ask ONE clarifying question:
- What's the input?
- What's the expected output?
- What's the edge case that motivated this?

Do NOT brainstorm or expand scope. RED phase is about a SINGLE failing test for ONE behavior.

### 2. Locate the test

Detect the test framework from the project:
- Python: `pytest` / `pytest-django` (look for `pyproject.toml` or `pytest.ini`)
- Node/TS: `vitest` / `jest` / `playwright` (look for `package.json` scripts)
- Ruby: `rspec` / `minitest`
- Go: built-in `testing`

Find the natural location for the test:
- Existing test file for the same module? Add there.
- New file? Use the project's test naming convention (e.g., `test_*.py`, `*.test.ts`, `*_spec.rb`).

### 3. Write ONLY the test

- Just the assertion. No fixture refactoring, no helper extraction. YAGNI.
- The test must reference the function/class **as if it already exists** — so it fails by `ImportError` / `NameError` / `MethodMissing`, not by syntax error.
- For Django: use `pytest-django` patterns (`@pytest.mark.django_db`, `client` fixture).
- Type hints are optional in test code — match the project style.

### 4. Run the test and CONFIRM failure

Run the test in foreground (never background pytest by default, never stack runs).

```bash
# Examples:
pytest path/to/test_file.py::test_name -xvs
npm test -- path/to/file.test.ts -t "test name"
```

Verify:
- The test ran (no syntax error blocking collection)
- The test FAILED (not errored from missing import only — that's OK as the failure mode for new functions)
- The failure message clearly says what's missing

If the test PASSES on first run, you wrote it wrong — the implementation already exists or the assertion is too loose. Stop and report.

### 5. Report and STOP

Output exactly this format:

```
🔴 RED phase complete

Test: <file>:<line> — <test name>
Failure: <one-line summary of the assertion or error>

GREEN phase needs to:
  <one or two sentences describing the minimal implementation that would make this test pass>

DO NOT proceed to GREEN. Re-invoke /red for the next behavior, or implement GREEN manually.
```

Do NOT continue to write the implementation. The point of `/red` is the discipline of stopping here and verifying you saw red before going green.

$ARGUMENTS
