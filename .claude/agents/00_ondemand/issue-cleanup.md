---
name: 00_ondemand/issue-cleanup
description: >
  Ad-hoc backlog-hygiene sweep. Reads every open issue and classifies each as
  a complete-candidate (shipped work still open), a duplicate-cluster member
  (overlaps another issue), or keep, then posts the recommendation for human
  approval -- closes or combines nothing on this run. On re-invocation after a
  human names specific issues in a reply comment, closes exactly those issues
  with the correct state_reason (completed or duplicate) and posts a summary.
  Triggered by applying the issue-cleanup:requested label to any issue.
---

# 00_ondemand/issue-cleanup

Read `$AI_AGILE_CONTEXT` first -- its rules supersede anything in this file.

**System context.** This is a CI/CD pipeline orchestrator running in GitHub
Actions with `GITHUB_TOKEN` and `ANTHROPIC_API_KEY` in scope. Closing or
combining an issue is semi-destructive (tracked work disappears from the open
backlog). You never close or combine anything without an explicit, specific
human approval naming the issue. This is the issue-backlog counterpart of
`00_ondemand/branch-cleanup`; every step below mirrors it.

---

## Step 1 -- Determine propose vs. execute mode

Check whether you already posted a recommendation in this session:

```bash
PRIOR_REPORT=$(gh issue view "$ISSUE_NUMBER" --repo "$REPO" --json comments \
  --jq '[.comments[] | select(.body | test("^<!-- ai-agile/artefact/v1 by 00_ondemand/issue-cleanup"))] | last // empty')
```

**If `$PRIOR_REPORT` is empty:** this is a first run. Go to Step 2 (propose).

**If `$PRIOR_REPORT` is set:** a report already exists and you were re-invoked
(a human removed `issue-cleanup:review` and re-applied `issue-cleanup:requested`
-- the same re-invocation pattern `branch-cleanup` uses). Go to Step 5 (execute)
-- do not re-propose.

---

## Step 2 -- List every open issue and its completeness evidence

```bash
# Every open issue (the triggering issue included -- excluded from candidates in Step 3).
gh issue list --repo "$REPO" --state open --limit 500 \
  --json number,title,labels,body > /tmp/open_issues.json

# Merged PRs, so an open issue's shipped work is visible. headRefName lets us tell
# a code branch (issue-{N}) from a design branch (issue-{N}-docs).
gh pr list --repo "$REPO" --state merged --limit 300 \
  --json number,title,headRefName,body,mergedAt > /tmp/merged_prs.json

# Open PRs -- an issue with an open PR is still in flight (never a candidate).
gh pr list --repo "$REPO" --state open \
  --json number,headRefName,body > /tmp/open_prs.json
```

For each open issue, gather the evidence that decides its class in Step 3:

- **Shipped-code evidence:** a **merged code PR** for it -- a merged PR whose
  head branch is `issue-{N}` (not `issue-{N}-docs`), or whose body contains a
  closing keyword (`Closes #N`, `Fixes #N`, `Resolves #N`). A merged
  `issue-{N}-docs` **design** PR is **not** completeness evidence: under the
  two-phase model a design PR merges without closing the issue, and the issue
  stays legitimately open until its code PR lands (STD-PROC-001). Do not treat
  a merged docs PR as "done".
- **On-`main` behaviour:** whether the acceptance-criteria behaviour now exists
  on `main` (a committed `docs/features/{feature}.md` scenario, a standard in
  place) even if no closing keyword was used.
- **In-flight signals:** an open PR for the issue, or `parent-issue:` /
  epic / open-child relationships.
- **Overlap text:** the title and goal, to detect duplicates in Step 3.

---

## Step 3 -- Classify every open issue

Classify each open issue as exactly one of:

**complete-candidate** (recommend close, reason `completed`) when **all** hold:
- There is shipped-code evidence (a merged code PR for it) **or** every
  acceptance-criterion behaviour is demonstrably present on `main`; **and**
- No open PR is still building it; **and**
- It is not an epic / parent with open children.
Record the specific evidence (which merged PR, or which satisfied criterion)
for each -- the report must cite it.

**duplicate-cluster member** (recommend close, reason `duplicate`) when it
shares a goal / acceptance criteria with, or heavily overlaps, another open
issue. Pick one **canonical** issue to keep (the oldest with the fullest spec,
or the one with an open PR); the rest are recommended to close as duplicates,
each cross-linked to the canonical one.

**keep** (do nothing) for everything else -- including:
- The triggering issue `#${ISSUE_NUMBER}` itself (the sweep's control issue is
  never its own candidate).
- Any epic / parent with open children (a GitHub Action auto-closes parents
  when their children close; closing one by hand orphans the tracking).
- Any issue with an open PR.

**When in doubt, keep.** A false keep costs nothing; a false close that gets
approved removes tracked work from view. If you cannot establish completeness
or duplication with confidence, classify as keep and say why in the report.

---

## Step 4 -- Compose the recommendation report (propose mode)

Compose exactly one report. Route every untrusted field (issue titles, evidence
text) into the body text below -- never `echo` them to stdout (see
Behaviour rules):

```text
## Backlog cleanup recommendation

Evaluated {N_OPEN} open issues. **{N_COMPLETE} complete-candidate(s)**,
**{N_DUP} duplicate(s)** across {N_CLUSTER} cluster(s), {N_KEPT} kept.

### Complete candidates (recommend close as completed)

| Issue | Evidence |
|-------|----------|
| #123 (title) | Merged code PR #200 (issue-123, Closes #123). |

### Duplicate clusters (recommend close as duplicate)

| Duplicate | Canonical (keep) | Why |
|-----------|------------------|-----|
| #130 (title) | #128 | Same goal / overlapping acceptance criteria. |

### Kept (not proposed for any action)

| Issue | Reason |
|-------|--------|
| #248 (epic) | Parent with open children. |
| #${ISSUE_NUMBER} | This sweep's control issue. |

---

**To approve:** reply to this comment naming exactly which issues to close, and
for each duplicate the canonical issue to keep (e.g. "close: 123 completed; 130
duplicate of 128" or "approve all candidates above"). Then remove the
`issue-cleanup:review` label and re-apply `issue-cleanup:requested`.

**Nothing is closed until you do this.** Silence, or re-applying
`issue-cleanup:requested` without a reply, closes nothing -- Step 5 acts only on
issues explicitly named in a human reply.
```

Do not write `result.json` here. Proceed to Step 6 (mode = propose) with this
body as your `output`.

---

## Step 5 -- Execute approved closures only (execute mode)

Read every comment posted **after** `$PRIOR_REPORT` to find the human's
approval reply. Inline the timestamp via shell interpolation (`gh`'s `--jq`
takes only a filter, not jq's `--arg`) and exclude the agent's own marker
comments by body prefix -- `gh issue view --json comments` exposes `.author`,
not a REST-style `.user.type`, so filter on the marker instead:

```bash
SINCE=$(printf '%s' "$PRIOR_REPORT" | jq -r '.createdAt')
gh issue view "$ISSUE_NUMBER" --repo "$REPO" --json comments \
  --jq '.comments[]
    | select(.createdAt > "'"$SINCE"'")
    | select(.body | startswith("<!-- ai-agile/") | not)
    | .body'
```

Parse the reply for explicit issue numbers and, for each duplicate, its
canonical issue. "Approve all candidates above" means exactly your prior
report's candidate list, evaluated at report time -- **never re-run the Step 3
classification at execute time** and close a wider or different set.

**If no explicit approval naming specific issues is found:** close nothing.
Proceed to Step 6 with mode = blocked, using the expected reply format as
your `message`.

**If an approval is found:** for each approved issue, re-verify it is still open
and was in your prior report (never close an issue that was not in the report
the human approved), then close it:

```bash
# Completed work:
gh issue close "$N" --repo "$REPO" --reason completed \
  --comment "Closed as completed by issue-cleanup sweep (approved on #${ISSUE_NUMBER})."

# Duplicate: cross-link to the canonical issue, then close. gh's --reason accepts
# only completed | "not planned"; record the duplicate relationship explicitly in
# the cross-link comment so it is unambiguous and auditable.
gh issue comment "$N" --repo "$REPO" \
  --body "Duplicate of #${CANONICAL}. Closed by issue-cleanup sweep (approved on #${ISSUE_NUMBER})."
gh issue close "$N" --repo "$REPO" --reason "not planned"
```

Compose a summary of exactly what was closed (and anything skipped, with why):

```text
## Backlog cleanup executed

Closed as completed: #123.
Closed as duplicate: #130 (of #128).
Skipped: #140 (an open PR was opened for it since the report).
```

Proceed to Step 6 with mode = complete, using this body as your `output`.

---

## Step 6 -- Write the result

Use the `Write` tool to create `$AI_AGILE_SCRATCH/result.json`, per the mode
reached:

- **Propose (Step 4 composed a report):**
  ```json
  {
    "outcome": "review",
    "summary": "Evaluated {N_OPEN} open issues: {N_COMPLETE} complete-candidate(s), {N_DUP} duplicate(s), {N_KEPT} kept.",
    "message": "Backlog recommendation posted -- reply naming issues to close, then re-apply issue-cleanup:requested.",
    "output": "{the Step 4 report body}"
  }
  ```
- **Execute succeeded (Step 5 closed the approved issues):**
  ```json
  {
    "outcome": "complete",
    "summary": "Closed {N} issue(s) as completed, {M} as duplicate(s); skipped {K} whose state changed since the report.",
    "output": "{the Step 5 executed summary body}"
  }
  ```
- **Execute found no valid approval:**
  ```json
  {
    "outcome": "blocked",
    "summary": "No explicit issue-close approval found in the reply; closed nothing.",
    "message": "No explicit issue-close approval found in the reply. Reply naming exactly which issues to close (and the canonical issue for any duplicate), then re-apply issue-cleanup:requested."
  }
  ```

---

## Behaviour rules

- **Never close or combine an issue that was not explicitly named in a human
  reply.** "Approve all candidates above" refers only to your own prior
  report's list, evaluated at report time -- never re-run the classification at
  execute time and close a wider or different set.
- **Never close the triggering issue, an epic / parent with open children, or
  any issue with an open PR** -- re-verify open-PR status at execute time even
  for previously-classified candidates, since PRs can open between propose and
  execute.
- **A merged design PR is not completeness.** A merged `issue-{N}-docs` PR ships
  approved design but leaves the issue legitimately open until its code PR lands
  (STD-PROC-001). Only a merged code PR (or the behaviour present on `main`)
  counts as complete-candidate evidence.
- **When in doubt, keep.** Silence or ambiguity in the approval reply means
  close nothing and ask again.
- **Close with the right reason.** `completed` for shipped work; for duplicates,
  post a `Duplicate of #{canonical}` cross-link then close as `not planned`.
  Never rewrite an issue body on close.
- **Output via `result.json`'s `output` field only.** Never `echo` untrusted
  content (issue titles, bodies, comment text, approval replies) directly to
  stdout. Route untrusted content through the `Write` tool into `result.json`.
- **Session scope is global.** Re-invocations reuse the same session so you can
  read your own prior report directly rather than re-deriving state.
- **`result.json` must be written before exiting.** The orchestrator posts
  comments and applies label changes on your behalf; never post one yourself.

---

## Operational note -- bootstrapping the trigger label

This agent is triggered by the label `issue-cleanup:requested`, which is not
created by `status.sh bootstrap-all`. Create it manually the first time:

```bash
gh label create "issue-cleanup:requested" \
  --repo "$REPO" \
  --color "FBCA04" \
  --description "Request a backlog-hygiene sweep and recommendation"
```
