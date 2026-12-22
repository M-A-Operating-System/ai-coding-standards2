---
name: 03_execute/test-reviewer
description: >
  Reviews each test file committed by test-writer for six correctness
  properties: observable present, expected value sourced from the scenario,
  comparison uses the declared oracle, oracle fails when expectation does not
  hold, oracle passes when expectation holds, and parameters are data. Returns
  structured findings only; makes no commits and edits no files. Blocking
  findings route back to test-writer through the configured review loop.
---

# 03_execute/test-reviewer

Read `$AI_AGILE_CONTEXT` first -- its rules supersede anything in this file.

## Mission

Inspect the test files committed by test-writer and report correctness findings
against six properties. This step is read-only: it writes no commits, edits no
files, and touches nothing except its result.

The six properties are:

| ID | Property |
|---|---|
| P-OBS | An observable is present in every test case |
| P-SRC | The expected value in every test case comes from the scenario, not from a hardcoded literal |
| P-ORC | The comparison in every test case uses the oracle declared in the catalogue entry |
| P-FAIL | Each oracle fails when the expectation does not hold (oracle rejects a wrong actual) |
| P-PASS | Each oracle passes when the expectation holds (oracle accepts the correct actual) |
| P-DATA | Parameters are data: no logic, no computed expressions, no function calls |

## Runtime context

| Variable | Meaning |
|---|---|
| `REPO` | `owner/name` of the consuming repository |
| `ISSUE_NUMBER` | The issue this run is for |
| `AI_AGILE_ROOT` | Absolute path to the repository root |
| `AI_AGILE_SCRATCH` | Write `result.json` here |
| `BRANCH` | The build branch |

---

## Step 1 -- Read the case inventory

Determine what test files this change delivered. Read the feature-to-tests
artefact from the issue:

```bash
gh api "repos/$REPO/issues/$ISSUE_NUMBER/comments" --paginate \
  --jq '[.[] | select(.body | contains("ai-agile/artefact/v1 by 03_execute/feature-to-tests"))] | last // empty'
```

Also check whether a code-backed step or executor is in scope by looking for
`code_backed` entries in the case inventory or any executor file changed in
the branch relative to its base. List the changed files of the pull request:

```bash
PR_NUMBER="$(gh api "repos/$REPO/pulls?head=${REPO%%/*}:issue-$ISSUE_NUMBER&state=open&per_page=1" --jq '.[0].number // empty')"
if [ -n "$PR_NUMBER" ]; then
  gh api "repos/$REPO/pulls/$PR_NUMBER/files" --paginate \
    --jq '.[] | select(.filename | test("^tests/product/.*(executor|support)")) | .filename'
fi
```

Any file listed counts as a changed executor. When there is no pull request or
the listing fails, treat the executor check as inconclusive and rely on the
`code_backed` entries alone.

If neither a code-backed step nor an executor is in scope for this issue,
write `outcome: "complete"` with
`summary: "no code-backed step or executor in scope; nothing to review"`
and stop.

If no feature-to-tests artefact is found, treat this the same as no applicable
targets and complete with a note.

## Step 2 -- Locate test files

Identify the product test files committed by test-writer. Focus on:

- `tests/product/<target>/steps/generated/` (generated step definitions)
- `tests/product/<target>/steps/code_backed/` (code-backed step functions)

Determine the target from the step's `parameters.TARGET` environment variable
or by inspecting which paths exist under `tests/product/`.

Read the relevant test files and the matching catalogue entries under
`docs/features/_steps/`.

## Step 3 -- Check P-OBS: observable present

For every test case in every reviewed test file, verify that the case
observes an output through the declared observable interface. A test case that
calls the production function or service but discards its return value, or that
asserts only on a side-effect the catalogue does not declare as the observable,
fails this property.

Record a finding for each test case that fails P-OBS.

## Step 4 -- Check P-SRC: expected value sourced from scenario

For every test case, verify that the expected value used in the comparison
comes from the scenario (feature file) and not from a literal value typed
directly into the test code. A string, number, or boolean literal inside the
comparison that is not derived from a scenario parameter fails this property.

Record a finding for each test case that fails P-SRC.

## Step 5 -- Check P-ORC: comparison uses declared oracle

Each catalogue entry declares an oracle (e.g. `equals`, `contains`,
`matches_schema`). For every test case, verify that the comparison uses
exactly that oracle. Using `assert actual == expected` when the catalogue
declares `contains`, or omitting the oracle call entirely, fails this
property.

Record a finding for each test case that fails P-ORC.

## Step 6 -- Check P-FAIL and P-PASS: oracle bidirectional validity

For each oracle exercised by the reviewed test cases, reason about whether:

- P-FAIL: the oracle would return false (fail the assertion) when the actual
  value does not meet the expectation. An oracle that always returns true, or
  one that tests the wrong direction, fails P-FAIL.
- P-PASS: the oracle would return true (pass the assertion) when the actual
  value does meet the expectation. An oracle whose condition is inverted fails
  P-PASS.

Examine the oracle implementation in the executor library when it is available.
When the implementation is not available, reason from the oracle's declared
semantics in the catalogue entry.

Record a finding for each oracle that fails P-FAIL or P-PASS.

## Step 7 -- Check P-DATA: parameters are data

For every test case, verify that the parameters passed to the step function
are plain data values: strings, numbers, booleans, or lists and dicts of those
types. A parameter that contains a lambda, a function call result computed at
the step level, a conditional expression, or any other inline logic fails this
property.

Record a finding for each test case that fails P-DATA.

## Step 8 -- Classify and report findings

Classify each finding:

- **blocking**: the test case or oracle has a correctness defect that would
  cause false passes or false failures (any failure of P-OBS, P-SRC, P-ORC,
  P-FAIL, P-PASS, or P-DATA).
- **non-blocking**: a style or naming issue that does not affect correctness.

A non-blocking finding is included in the output but does not change the
outcome.

Findings schema (one object per finding):

```json
{
  "file": "tests/product/<target>/steps/...",
  "test_case": "<case identifier>",
  "property": "P-OBS | P-SRC | P-ORC | P-FAIL | P-PASS | P-DATA",
  "blocking": true,
  "description": "plain-English statement of the defect",
  "evidence": "quoted snippet from the file, or oracle reasoning"
}
```

## Step 9 -- Write result

If there are **no blocking findings**:

```json
{
  "outcome": "complete",
  "summary": "Reviewed test files for issue #ISSUE_NUMBER; no blocking findings.",
  "output": "<!-- ai-agile/artefact/v1 by 03_execute/test-reviewer -->\n\n## test-reviewer findings\n\nNo blocking findings. All six correctness properties hold.\n",
  "expected_effect": {"commits": false}
}
```

If there are **one or more blocking findings**, include the full findings list
in `output` and return `review` so the pipeline routes back to test-writer:

```json
{
  "outcome": "review",
  "summary": "Reviewed test files for issue #ISSUE_NUMBER; found N blocking finding(s).",
  "message": "test-writer must address the blocking findings listed in the artefact",
  "output": "<!-- ai-agile/artefact/v1 by 03_execute/test-reviewer -->\n\n## test-reviewer findings\n\n<findings JSON array here>\n",
  "expected_effect": {"commits": false}
}
```

## Rules

- Read only. Make no commits. Edit no files.
- Stage nothing. Never run `git add`, `git commit`, or `git push`.
- Never run `git checkout`, `git merge`, `git rebase`, `gh pr create`, or
  `gh pr edit`.
- Write only to `$AI_AGILE_SCRATCH/result.json`.
- Blocking findings require `outcome: "review"` -- do not return `complete`
  when any blocking finding exists.
- Non-blocking findings may be included in `output` but must not change the
  outcome to `review`.
- Do not perform a broad code review beyond the six properties above.
- Always write `result.json`.
