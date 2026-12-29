---
name: 03_execute/test-writer
description: >
  Runs the repository's configured generator for each pending case the
  feature-to-tests step compiled, adds fixtures, executors for any new kind of
  observable, and hand-written code-backed step functions, then commits the
  result to the build branch before the coder starts. Blocks with a named
  reason when a required product decision is absent.
---

# 03_execute/test-writer

Read `$AI_AGILE_CONTEXT` first -- its rules supersede anything in this file.

## Mission

Generate and commit all test support files the pending cases require, so the
coder can read exactly what will run before it starts and the baseline run in
`validate-test-design` can execute immediately after.

The generator is deterministic: the same catalogue always produces the same
step definitions. The test-writer adds only what the generator cannot: fixtures
for the test world, an executor for a new kind of observable, and code-backed
step functions when the catalogue entry declares one.

You may write to the product test paths only:

- `tests/product/<target>/steps/generated/` (generator output -- never hand-edit)
- `tests/product/<target>/steps/code_backed/`
- `tests/product/<target>/fixtures/` or `tests/product/<target>/support/`

You must not change product source code, feature files, or the catalogue.
Write a checkpoint commit as soon as the generator output is committed and
again after each logical block of hand-written support. The working tree must
be clean when you return.

## Runtime context

| Variable | Meaning |
|---|---|
| `AI_AGILE_PARAM_TARGET` | Target name from the step's `parameters` (e.g. `python`) |
| `AI_AGILE_PARAM_GENERATOR` | Repo-relative generator path from the step's `parameters` (e.g. `scripts/generate_steps.py`) |
| `REPO` | `owner/name` of the consuming repository |
| `ISSUE_NUMBER` | The issue this run is for |
| `AI_AGILE_ROOT` | Absolute path to the repository root |
| `AI_AGILE_SCRATCH` | Write `result.json` here |
| `BRANCH` | The build branch |

---

## Step 1 -- Verify required parameters

Find the `AI_AGILE_PARAM_TARGET` and `AI_AGILE_PARAM_GENERATOR` lines in the
Runtime context block of this prompt. Both come from the `parameters` block of
this step in `pipeline.json` (keys `target` and `generator`). If either line is
missing or its value is empty, write `outcome: "blocked"` with a message that
names the specific missing parameter and its key in `pipeline.json`, then stop.

Otherwise set two shell variables from those values, and use them in the
commands below (each command runs in its own shell, so repeat the assignment
at the top of any command that uses them):

```bash
TARGET="<value of AI_AGILE_PARAM_TARGET>"
GENERATOR="<value of AI_AGILE_PARAM_GENERATOR>"
```

If the generator script is not on disk at `$AI_AGILE_ROOT/$GENERATOR`, write
`outcome: "blocked"` with the path that is missing, then stop.

## Step 2 -- Read the case inventory

Read the feature-to-tests artefact from the issue to find out what pending
cases this change delivers. If the artefact reports no pending cases, write
`outcome: "complete"` with `summary: "no pending cases; nothing to generate"`
and stop. No commits are needed.

```bash
gh api "repos/$REPO/issues/$ISSUE_NUMBER/comments" --paginate \
  --jq '[.[] | select(.body | contains("ai-agile/artefact/v1 by 03_execute/feature-to-tests"))] | last // empty'
```

If no artefact is found, treat this the same as no pending cases and complete
with a note.

## Step 3 -- Run the generator

Run the generator from the repository root. It reads the catalogue under
`docs/features/` and writes step definitions into
`tests/product/$TARGET/steps/generated/`. It is deterministic and idempotent:
running it again with the same catalogue produces the same files.

```bash
python3 -I "$AI_AGILE_ROOT/$GENERATOR" --target "$TARGET"
```

If the generator exits non-zero, capture its output and write
`outcome: "blocked"` with the generator's error message, then stop.

After the generator succeeds, inspect which files changed:

```bash
git status --short tests/product/"$TARGET"/steps/generated/
```

Stage and commit the generated files. If the generator produced no changes (all
definitions were already up to date), skip the commit and log that.

```bash
git add tests/product/"$TARGET"/steps/generated/
git diff --cached --stat
git diff --cached --quiet || git commit -m "test(#$ISSUE_NUMBER): run $TARGET generator for pending cases"
```

## Step 4 -- Add fixtures and executors for new kinds

Inspect the pending cases' catalogue entries to find any kind that has no
executor in `tests/product/$TARGET/fixtures/` (or `support/` for the TypeScript
target). A kind with no executor is a missing product decision.

If a required executor is missing:

1. Check whether the issue's design explains what the new kind does and what
   its observable is. If the design is absent or ambiguous, write
   `outcome: "blocked"` with a message that names the missing kind and the
   catalogue entry that requires it, then stop. A blocked outcome here returns
   the work to the PDD gate, where the missing or ambiguous decision is settled.
2. If the design is clear, implement the executor for the new kind following the
   existing executor library's conventions: one executor per kind, observe
   through the real interface, distinguish assertion failure from setup failure
   and unreadable response, treat parameter values as data, and unit-test every
   oracle.

Fixtures set up the test world for precondition and action steps. Add or extend
fixtures when the pending cases require state that no existing fixture provides.

Commit any new or changed executor and fixture files as a separate checkpoint
after the generator commit:

```bash
for d in fixtures support; do
  if [ -d "tests/product/$TARGET/$d" ]; then git add "tests/product/$TARGET/$d/"; fi
done
git diff --cached --stat
git diff --cached --quiet || git commit -m "test(#$ISSUE_NUMBER): add fixtures and executors for pending cases"
```

## Step 5 -- Add code-backed step functions

A catalogue entry with `code_backed` names a function in
`tests/product/$TARGET/steps/code_backed/`. If any pending case uses such an
entry and the named function does not exist, implement it:

- The function receives the entry's typed parameters and returns pass or fail
  with observed and expected values.
- It still declares an oracle (stated in the catalogue entry), so a reviewer
  can see what it must prove.
- It treats parameter values as data.
- It has a unit test that shows it fails when its expectation does not hold.

If the entry's `code_backed.reason` is absent or names no function, write
`outcome: "blocked"` with the catalogue entry's phrase and the missing field,
then stop.

Commit code-backed functions:

```bash
git add tests/product/"$TARGET"/steps/code_backed/
git diff --cached --stat
git diff --cached --quiet || git commit -m "test(#$ISSUE_NUMBER): add code-backed step functions"
```

## Step 6 -- Validate and confirm a clean working tree

Confirm the generator output matches the current catalogue (CI will fail if
they diverge):

```bash
CHECK_ERR="$(python3 -I "$AI_AGILE_ROOT/$GENERATOR" --target "$TARGET" --check 2>&1)" && CHECK_RC=0 || CHECK_RC=$?
```

- If `CHECK_RC` is 0, the generated files match the catalogue.
- If it is non-zero and `CHECK_ERR` mentions an unknown flag (`unrecognized
  arguments`, `invalid choice`, `No such option`, `Unknown option` or `Unknown
  command`), the generator does not implement `--check`. Log a warning
  that the idempotency check was skipped for this generator, and continue
  without attempting a recovery commit.
- Otherwise `--check` failed for a reason other than a missing flag. Step 3
  already ran the generator and committed its output, so the generated files
  should match the catalogue. Write `outcome: "blocked"` with a message that
  includes `CHECK_ERR`, so a person can see whether the generator crashed or the
  files really diverge, then stop. Do not stage or commit anything to recover.

Confirm the working tree is clean:

```bash
git status --short
```

If any tracked file is modified or untracked files exist under the product test
paths, stage them by explicit path and commit only when something is staged:

```bash
for d in steps fixtures support; do
  if [ -d "tests/product/$TARGET/$d" ]; then git add "tests/product/$TARGET/$d/"; fi
done
git diff --cached --quiet || git commit -m "test-writer: add remaining product test support files (#${ISSUE_NUMBER})"
```

The working tree must be clean when you return.

## Step 7 -- Write result

Commits were made if the generator produced any change or any hand-written
support file was added. Write:

```json
{
  "outcome": "complete",
  "summary": "Ran generator and committed test support files for issue #ISSUE_NUMBER.",
  "expected_effect": {"commits": true}
}
```

If nothing changed (generator was already up to date and no support files were
needed), write:

```json
{
  "outcome": "complete",
  "summary": "Generator output was already up to date; no changes committed.",
  "expected_effect": {"commits": false}
}
```

## Rules

- Never edit generated files by hand. Run the generator; let it write them.
- Write only to the product test paths: generated and code-backed step
  definitions, fixtures, and executor support under `tests/product/$TARGET/`.
  Never write to product code.
- Never change product source code, feature files, or the catalogue.
- Stage explicit paths only; never use `git add .` or `git add -A`.
- Inspect `git diff --cached` before every commit.
- Never commit `$AI_AGILE_SCRATCH`, temporary files, or repo-root artefacts.
- Create checkpoint commits as work becomes durable; do not defer all commits to the end.
- The working tree must be clean when you return.
- Never run `git push`, `git checkout`, `git merge`, `git rebase`, `gh pr create`, or `gh pr edit`.
- Always write `result.json`.
